"""O ciclo do agente (roda a cada N minutos):

1. Lê o WhatsApp do dono: respostas a perguntas escaladas e comandos (#aprender, #pausar...).
   Para cada resposta: escreve a mensagem ao cliente, envia na plataforma e aprende.
2. Para cada loja e canal: abre as conversas com mensagens novas do cliente e decide
   responder / escalar ao dono / ignorar.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Callable

import anthropic

from . import seguranca
from .cerebro import Cerebro, ErroIA
from .config import Canal, Config, Loja
from .conhecimento import BaseConhecimento, Escalonamento
from .modelos import Conversa, Decisao, RespostaDono
from .navegador import Navegador
from .util import resumir
from .plataformas import (AdaptadorBase, ErroPlataforma, NaoLogado, SeletoresNaoCalibrados, SeletorQuebrado,
                          criar_adaptador)
from .whatsapp import (AJUDA, WhatsAppBase, WhatsAppCloudAPI, WhatsAppDesativado, WhatsAppWeb, texto_escalonamento,
                       texto_simples)

log = logging.getLogger(__name__)

MAX_TENTATIVAS_ENTREGA = 3


def transcricao(conversa: Conversa, limite: int = 10) -> str:
    return "\n".join(f"{'CLIENTE' if m.autor == 'cliente' else 'LOJA'}: {m.texto}" for m in conversa.mensagens[-limite:])


class Agente:
    def __init__(self, cfg: Config, cerebro: Cerebro | None = None, db: BaseConhecimento | None = None,
                 navegador_factory: Callable[[dict[str, Any]], Navegador] = Navegador):
        self.cfg = cfg
        self.db = db or BaseConhecimento(cfg.pasta_dados / "agente.db")
        self.cerebro = cerebro or Cerebro(cfg.ia, cfg.respostas)
        self.simulacao = cfg.modo_simulacao
        self.navegador_factory = navegador_factory
        self.nav: Navegador | None = None
        self.wa: WhatsAppBase = WhatsAppDesativado()
        self.stats: Counter = Counter()

    # ------------------------------------------------------------------ infraestrutura
    def _criar_whatsapp(self, nav: Navegador) -> WhatsAppBase:
        w = self.cfg.whatsapp
        if not w.get("ativo"):
            return WhatsAppDesativado()
        if w.get("metodo") == "cloud_api":
            return WhatsAppCloudAPI(w["numero_dono"], w.get("cloud_api", {}))
        return WhatsAppWeb(nav.nova_pagina(w.get("perfil", "principal")), w["numero_dono"], self.db,
                           w.get("seletores"))

    def _avisar_dono(self, texto: str) -> bool:
        try:
            self.wa.enviar(texto_simples(texto))
            return True
        except Exception as e:
            log.error("Não consegui mandar mensagem no WhatsApp: %s", e)
            return False

    def _alertar(self, chave: str, texto: str, intervalo_horas: float = 6) -> None:
        """Avisa o dono de um problema, no máximo uma vez a cada `intervalo_horas`."""
        ultimo = self.db.obter_estado(f"alerta:{chave}")
        if ultimo and datetime.fromisoformat(ultimo) > datetime.now() - timedelta(hours=intervalo_horas):
            return
        if self._avisar_dono(f"⚠️ {resumir(texto, 400)}"):
            self.db.definir_estado(f"alerta:{chave}", datetime.now().isoformat(timespec="seconds"))

    def _canal(self, loja: Loja, nome: str) -> Canal:
        for c in loja.canais:
            if c.nome == nome:
                return c
        raise ErroPlataforma(f"canal {nome} não está mais configurado na loja {loja.id}")

    def _assinar(self, texto: str) -> str:
        assinatura = (self.cfg.respostas.get("assinatura") or "").strip()
        texto = seguranca.limpar(texto)
        return f"{texto}\n{assinatura}" if assinatura else texto

    # ------------------------------------------------------------------ ciclo
    def executar_ciclo(self, somente_lojas: set[str] | None = None, aviso_inicial: bool = False) -> Counter:
        self.stats = Counter()
        inicio = datetime.now()
        self.db.sincronizar_padroes(self.cfg.mensagens_padrao)
        modo = "SIMULAÇÃO (nada é enviado)" if self.simulacao else "REAL"
        log.info("===== Ciclo iniciado — modo %s =====", modo)
        with self.navegador_factory(self.cfg.navegador) as nav:
            self.nav = nav
            try:
                self.wa = self._criar_whatsapp(nav)
            except Exception as e:
                log.error("WhatsApp indisponível neste ciclo: %s", e)
                self.wa = WhatsAppDesativado()
            try:
                self.processar_whatsapp()
            except Exception as e:
                log.exception("Erro lendo o WhatsApp: %s", e)
            self.reentregar_pendentes()
            if aviso_inicial and self.cfg.whatsapp.get("avisar_ao_ligar", True):
                self._aviso_ligado()

            if self.db.obter_estado("pausado") == "1":
                log.info("Agente pausado pelo dono (#retomar para voltar). Lojas não processadas.")
            else:
                for loja in self.cfg.lojas:
                    if somente_lojas is not None:
                        if loja.id not in somente_lojas:
                            continue
                    elif not loja.ativo:
                        continue
                    for canal in loja.canais:
                        self._processar_canal_seguro(loja, canal)
            self.nav = None
        duracao = (datetime.now() - inicio).seconds
        u = self.cerebro.uso_tokens
        log.info("===== Ciclo concluído em %ds: %s | tokens: entrada %d (cache %d), saída %d =====",
                 duracao, dict(self.stats) or "nada novo", u["entrada"], u["cache_lido"], u["saida"])
        return self.stats

    def _aviso_ligado(self) -> None:
        """Avisa no WhatsApp que o agente (re)começou, por exemplo depois de o computador ser religado."""
        pendentes = len(self.db.escalonamentos("pendente"))
        partes = [f"▶️ Agente ligado às {datetime.now().strftime('%H:%M')}"
                  f" ({'modo simulação' if self.simulacao else 'respondendo clientes'})."]
        if self.db.obter_estado("pausado") == "1":
            partes.append("Atenção: continuo PAUSADO (mande #retomar para voltar a responder).")
        partes.append(f"Perguntas aguardando você: {pendentes}." if pendentes else "Nenhuma pergunta aguardando você.")
        self._avisar_dono(" ".join(partes))

    def _processar_canal_seguro(self, loja: Loja, canal: Canal) -> None:
        try:
            self.processar_canal(loja, canal)
        except SeletoresNaoCalibrados as e:
            log.warning(str(e))
            self._alertar(f"calibrar:{loja.id}:{canal.nome}", str(e), intervalo_horas=24)
        except (NaoLogado, SeletorQuebrado) as e:
            log.error(str(e))
            self._alertar(f"erro:{loja.id}:{canal.nome}:{type(e).__name__}", str(e), intervalo_horas=6)
        except anthropic.AuthenticationError:
            raise
        except Exception as e:
            log.error("Erro em %s / %s: %s", loja.nome, canal.nome, e, exc_info=log.isEnabledFor(logging.DEBUG))
            self.stats["erros"] += 1
            self._alertar(f"erro:{loja.id}:{canal.nome}", f"Erro em {loja.nome} / {canal.nome}: {e}", intervalo_horas=6)

    def processar_canal(self, loja: Loja, canal: Canal) -> None:
        assert self.nav is not None
        if not canal.calibrado():
            raise SeletoresNaoCalibrados(
                f"{loja.nome} ({loja.nome_plataforma}) / {canal.nome}: ainda não calibrado. "
                f"Rode: python -m agente calibrar --loja {loja.id} --canal {canal.nome}")
        pagina = self.nav.nova_pagina(loja.perfil)
        try:
            adaptador = criar_adaptador(loja, canal, pagina)
            revisitar = self.db.clientes_para_revisitar(loja.id, canal.nome)
            for conversa in adaptador.listar_pendentes(revisitar):
                self.tratar_conversa(loja, canal, adaptador, conversa)
        finally:
            self.nav.fechar_pagina(pagina)

    # ------------------------------------------------------------------ atendimento
    def tratar_conversa(self, loja: Loja, canal: Canal, adaptador: AdaptadorBase, conversa: Conversa) -> None:
        if self.db.ja_tratada(conversa.msg_hash):
            return
        self.stats["conversas"] += 1
        esc_aberto = self.db.escalonamento_aberto_da_conversa(loja.id, canal.nome, conversa.chave)
        padroes = self.db.padroes_para(loja.id, loja.plataforma)
        aprendidos = self.db.relevantes(conversa.texto_pendente, loja.id, loja.plataforma, conversa.produto,
                                        int(self.cfg.ia.get("max_conhecimento_no_prompt", 25)))
        try:
            decisao = self.cerebro.decidir(loja, canal, conversa, padroes, aprendidos, esc_aberto)
        except ErroIA as e:
            decisao = Decisao("escalar", "", 0.0, f"problema na IA: {e}", conversa.texto_pendente[:200], [])
        except anthropic.AuthenticationError:
            raise
        except anthropic.APIError as e:
            log.error("API do Claude indisponível (%s); tento esta conversa no próximo ciclo.", e)
            self._registrar(conversa, "responder", None, None, f"erro na API: {e}", "erro")
            self.stats["erros"] += 1
            return

        if decisao.acao == "responder":
            texto = self._assinar(decisao.resposta)
            problemas = seguranca.verificar(texto, canal.limite_caracteres)
            if problemas:
                decisao.acao = "escalar"
                decisao.motivo = f"a resposta da IA foi barrada pela trava de segurança ({'; '.join(problemas)})"
            else:
                self._enviar_resposta(adaptador, conversa, decisao, texto)
                return
        if decisao.acao == "escalar":
            self._escalar(loja, canal, adaptador, conversa, decisao, esc_aberto)
            return
        log.info("[%s] %s: ignorada (%s)", loja.nome, conversa.cliente, decisao.motivo)
        self._registrar(conversa, "ignorar", None, decisao.confianca, decisao.motivo, "ignorado")
        self.stats["ignoradas"] += 1

    def _registrar(self, conversa: Conversa, acao: str, resposta: str | None, confianca: float | None,
                   motivo: str | None, status: str) -> None:
        self.db.registrar_interacao(conversa.loja_id, conversa.canal, conversa.chave, conversa.cliente,
                                    conversa.msg_hash, conversa.texto_pendente, acao, resposta, confianca, motivo,
                                    status)

    def _enviar_resposta(self, adaptador: AdaptadorBase, conversa: Conversa, decisao: Decisao, texto: str) -> None:
        if self.simulacao:
            log.info("[SIMULAÇÃO] %s disse: %r\n    → responderia (confiança %.2f): %r",
                     conversa.cliente, conversa.texto_pendente, decisao.confianca, texto)
            self._registrar(conversa, "responder", texto, decisao.confianca, decisao.motivo, "simulado")
            self.stats["simuladas"] += 1
            return
        try:
            confirmado = adaptador.responder(conversa, texto)
        except Exception as e:
            log.error("Falha ao enviar para %s: %s", conversa.cliente, e)
            self._registrar(conversa, "responder", texto, decisao.confianca, f"falha no envio: {e}", "erro")
            self.stats["erros"] += 1
            return
        log.info("✔ Respondido %s: %r", conversa.cliente, texto)
        motivo = decisao.motivo if confirmado else f"{decisao.motivo} (envio não confirmado na tela)"
        self._registrar(conversa, "responder", texto, decisao.confianca, motivo, "enviado")
        self.db.registrar_uso(decisao.conhecimento_usado)
        self.stats["respondidas"] += 1

    def _escalar(self, loja: Loja, canal: Canal, adaptador: AdaptadorBase, conversa: Conversa, decisao: Decisao,
                 esc_aberto: Escalonamento | None) -> None:
        if self.simulacao:
            log.info("[SIMULAÇÃO] %s disse: %r\n    → mandaria para o seu WhatsApp. Motivo: %s",
                     conversa.cliente, conversa.texto_pendente, decisao.motivo)
            self._registrar(conversa, "escalar", None, decisao.confianca, decisao.motivo, "simulado")
            self.stats["simuladas"] += 1
            return

        contexto = transcricao(conversa)
        if esc_aberto:
            codigo = esc_aberto.codigo
            self.db.atualizar_escalonamento(codigo, pergunta=f"{esc_aberto.pergunta} | {decisao.resumo_pergunta}",
                                            contexto=contexto, msg_hash=conversa.msg_hash)
            aviso = texto_simples(
                f"O cliente da pergunta *#{codigo}* ({conversa.cliente}, {loja.nome}) mandou mais:\n"
                f"\"{conversa.texto_pendente[:600]}\"\nResponda com #{codigo} e a resposta.")
            mandar_aguarde = False
        else:
            codigo = self.db.criar_escalonamento(loja.id, canal.nome, conversa.chave, conversa.url, conversa.cliente,
                                                 conversa.produto, decisao.resumo_pergunta, contexto,
                                                 conversa.msg_hash)
            aviso = texto_escalonamento(codigo, loja.nome, loja.nome_plataforma, canal.nome, conversa.cliente,
                                        conversa.produto, conversa.texto_pendente, decisao.resumo_pergunta,
                                        decisao.motivo)
            mandar_aguarde = bool(self.cfg.respostas.get("enviar_aguarde_ao_escalar")) and canal.aceita_aguarde
        try:
            self.wa.enviar(aviso)
        except Exception as e:
            log.error("Não consegui escalar #%s pelo WhatsApp: %s", codigo, e)
            if not esc_aberto:
                self.db.atualizar_escalonamento(codigo, status="erro_whatsapp")
            self._registrar(conversa, "escalar", None, decisao.confianca, f"falha no WhatsApp: {e}", "erro")
            self.stats["erros"] += 1
            return
        log.info("↗ Escalado #%s (%s): %s", codigo, conversa.cliente, decisao.resumo_pergunta)
        if mandar_aguarde:
            aguarde = self._assinar(self.cfg.respostas["mensagem_aguarde"])
            try:
                adaptador.responder(conversa, aguarde)
            except Exception as e:
                log.warning("Não consegui mandar a mensagem de 'aguarde' para %s: %s", conversa.cliente, e)
        self._registrar(conversa, "escalar", None, decisao.confianca, f"#{codigo}: {decisao.motivo}", "escalado")
        self.stats["escaladas"] += 1

    # ------------------------------------------------------------------ WhatsApp do dono
    def processar_whatsapp(self) -> None:
        for msg in self.wa.ler_respostas():
            log.info("WhatsApp do dono: %r", msg.texto[:200])
            try:
                self.comando_do_dono(msg.texto)
            except Exception as e:
                log.exception("Erro tratando mensagem do dono: %s", e)
                self._avisar_dono(f"❌ Tive um erro processando sua mensagem: {e}")

    def comando_do_dono(self, texto: str) -> None:
        t = texto.strip()
        if re.match(r"#\s*(ajuda|help|comandos)\b", t, re.I):
            self._avisar_dono(AJUDA)
        elif re.match(r"#\s*pausar\b", t, re.I):
            self.db.definir_estado("pausado", "1")
            self._avisar_dono("⏸ Pausado. Não vou responder clientes até você mandar #retomar.")
        elif re.match(r"#\s*retomar\b", t, re.I):
            self.db.definir_estado("pausado", "0")
            self._avisar_dono("▶️ Voltei a responder os clientes.")
        elif re.match(r"#\s*status\b", t, re.I):
            r = self.db.resumo_hoje()
            pend = len(self.db.escalonamentos("pendente"))
            self._avisar_dono(f"📊 Hoje: {r.get('enviado', 0)} respondidas, {r.get('escalado', 0)} enviadas para você, "
                              f"{r.get('ignorado', 0)} ignoradas, {r.get('erro', 0)} erros. Aguardando você: {pend}.")
        elif re.match(r"#\s*pendentes\b", t, re.I):
            pend = self.db.escalonamentos("pendente")
            linhas = [f"#{e.codigo} — {e.cliente or 'cliente'}: {e.pergunta[:120]}" for e in pend[:15]]
            self._avisar_dono("⏳ Aguardando você:\n" + ("\n".join(linhas) if linhas else "nada 🎉"))
        elif m := re.match(r"#\s*ignorar\s+#?([A-Za-z0-9]{4})\b", t, re.I):
            codigo = m.group(1).upper()
            if self.db.escalonamento(codigo):
                self.db.atualizar_escalonamento(codigo, status="ignorado")
                self._avisar_dono(f"🗑 #{codigo} descartada.")
            else:
                self._avisar_dono(f"Não encontrei a pergunta #{codigo}.")
        elif m := re.match(r"#\s*aprender\s+(.+?)\s*(?:=|\|)\s*(.+)", t, re.I | re.S):
            pergunta, resposta = m.group(1).strip(), m.group(2).strip()
            self.db.adicionar_conhecimento(pergunta, resposta, origem="dono")
            self._avisar_dono(f"🧠 Aprendido!\nPergunta: {pergunta}\nResposta: {resposta}")
        elif m := re.match(r"#([A-Za-z0-9]{4})\b[\s:,.\-–]*(.*)", t, re.S):
            codigo, resposta = m.group(1).upper(), m.group(2).strip()
            if not resposta:
                self._avisar_dono(f"Faltou a resposta. Ex.: #{codigo} Temos sim, envio em 24h.")
                return
            self.resposta_do_dono(codigo, resposta)
        else:
            self._avisar_dono("Não entendi. " + AJUDA)

    def resposta_do_dono(self, codigo: str, resposta: str) -> bool:
        esc = self.db.escalonamento(codigo)
        if not esc:
            self._avisar_dono(f"Não encontrei a pergunta #{codigo}. Mande #pendentes para ver as abertas.")
            return False
        if esc.status == "respondido":
            self._avisar_dono(f"A pergunta #{codigo} já foi respondida.")
            return False
        loja = self.cfg.loja(esc.loja_id)
        canal = self._canal(loja, esc.canal)
        try:
            rd = self.cerebro.formular_resposta_do_dono(esc, resposta, loja)
        except Exception as e:
            log.warning("Não consegui reescrever a resposta do dono (%s); envio como ele escreveu.", e)
            rd = RespostaDono(resposta, False, esc.pergunta, resposta, False, False)
        texto = self._assinar(rd.resposta_cliente)
        problemas = seguranca.verificar(texto, canal.limite_caracteres)
        if problemas:
            self._avisar_dono(f"🚫 Não enviei a resposta de #{codigo} porque {'; '.join(problemas)} — as plataformas "
                              f"punem isso. Mande de novo: #{codigo} <nova resposta>")
            return False
        aprendeu = False
        if rd.aprender:
            self.db.adicionar_conhecimento(
                rd.pergunta_generalizada, rd.resposta_generalizada, origem="dono",
                loja_id=None if rd.vale_para_todas_lojas else loja.id,
                produto=esc.produto if (rd.especifico_do_produto and esc.produto) else None)
            aprendeu = True
        self.db.atualizar_escalonamento(codigo, status="aguardando_envio", resposta_dono=resposta,
                                        resposta_enviada=texto, tentativas=0)
        esc = self.db.escalonamento(codigo)
        assert esc is not None
        return self._entregar(esc, texto, aprendeu)

    def _entregar(self, esc: Escalonamento, texto: str, aprendeu: bool = False) -> bool:
        loja = self.cfg.loja(esc.loja_id)
        canal = self._canal(loja, esc.canal)
        sufixo = " e aprendi para as próximas" if aprendeu else ""
        if self.simulacao:
            log.info("[SIMULAÇÃO] Enviaria a resposta de #%s para %s: %r", esc.codigo, esc.cliente, texto)
            self.db.atualizar_escalonamento(esc.codigo, status="respondido")
            self._avisar_dono(f"🧪 (simulação) #{esc.codigo}: eu enviaria ao cliente{sufixo}:\n\"{texto}\"")
            return True
        if self.nav is None:
            raise RuntimeError("navegador não está aberto")
        pagina = self.nav.nova_pagina(loja.perfil)
        try:
            adaptador = criar_adaptador(loja, canal, pagina)
            conversa = adaptador.reabrir(esc.conversa_chave, esc.conversa_url, esc.cliente)
            if conversa is None:
                raise ErroPlataforma("não encontrei a conversa/pergunta na página")
            adaptador.responder(conversa, texto)
        except Exception as e:
            tentativas = esc.tentativas + 1
            log.error("Falha ao entregar #%s (tentativa %d): %s", esc.codigo, tentativas, e)
            if tentativas >= MAX_TENTATIVAS_ENTREGA:
                self.db.atualizar_escalonamento(esc.codigo, status="erro", tentativas=tentativas)
                self._avisar_dono(f"❌ Não consegui entregar a resposta de #{esc.codigo} para {esc.cliente} "
                                  f"({loja.nome}). Responda por lá manualmente:\n\"{texto}\"")
            else:
                self.db.atualizar_escalonamento(esc.codigo, tentativas=tentativas)
            return False
        finally:
            self.nav.fechar_pagina(pagina)
        self.db.atualizar_escalonamento(esc.codigo, status="respondido")
        self.db.registrar_interacao(loja.id, canal.nome, esc.conversa_chave, esc.cliente, f"dono:{esc.codigo}",
                                    esc.pergunta, "resposta_dono", texto, 1.0, f"#{esc.codigo}", "enviado")
        self.stats["respostas_do_dono"] += 1
        self._avisar_dono(f"✅ #{esc.codigo} respondida para {esc.cliente or 'o cliente'}{sufixo}:\n\"{texto}\"")
        return True

    def reentregar_pendentes(self) -> None:
        """Respostas do dono que não conseguimos entregar no ciclo anterior."""
        for esc in self.db.escalonamentos("aguardando_envio"):
            if esc.resposta_enviada:
                self._entregar(esc, esc.resposta_enviada)
