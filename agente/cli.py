"""Linha de comando do agente.  Use:  python -m agente <comando>   (python -m agente --help)"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterator

from .config import Config, ErroConfig, carregar_config
from .util import carregar_env

log = logging.getLogger("agente")


def configurar_log(cfg: Config | None, verboso: bool) -> None:
    nivel = logging.DEBUG if verboso else logging.INFO
    raiz = logging.getLogger()
    raiz.setLevel(nivel)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    formato = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%d/%m %H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formato)
    raiz.addHandler(console)
    if cfg is not None:
        arquivo = RotatingFileHandler(cfg.pasta_dados / "agente.log", maxBytes=5_000_000, backupCount=3,
                                      encoding="utf-8")
        arquivo.setFormatter(formato)
        raiz.addHandler(arquivo)
    for barulhento in ("httpx", "httpx2", "anthropic", "urllib3"):
        logging.getLogger(barulhento).setLevel(logging.WARNING)


@contextmanager
def trava(cfg: Config) -> Iterator[None]:
    """Impede que dois agentes rodem ao mesmo tempo (eles brigariam pelo mesmo Chrome)."""
    caminho = cfg.pasta_dados / "agente.lock"
    f = open(caminho, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise SystemExit("Já existe um agente rodando (feche a outra janela).")
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SystemExit("Já existe um agente rodando (feche a outra janela).")
        yield
    finally:
        f.close()


def dentro_da_janela(janela: dict[str, str] | None, agora: datetime | None = None) -> bool:
    if not janela:
        return True
    agora = agora or datetime.now()
    inicio = datetime.strptime(str(janela.get("inicio", "00:00")), "%H:%M").time()
    fim = datetime.strptime(str(janela.get("fim", "23:59")), "%H:%M").time()
    t = agora.time()
    return inicio <= t <= fim if inicio <= fim else (t >= inicio or t <= fim)


# ---------------------------------------------------------------------- comandos
def cmd_ciclo(args: argparse.Namespace, cfg: Config) -> None:
    from .ciclo import Agente
    somente = None
    if args.loja:
        somente = {cfg.loja(l).id for l in args.loja}  # valida os ids
    with trava(cfg):
        Agente(cfg).executar_ciclo(somente_lojas=somente)


def cmd_rodar(args: argparse.Namespace, cfg: Config) -> None:
    import anthropic

    from .ciclo import Agente
    from .conhecimento import BaseConhecimento

    intervalo = int(args.intervalo or cfg.intervalo_minutos)
    with trava(cfg):
        db = BaseConhecimento(cfg.pasta_dados / "agente.db")
        log.info("Agente iniciado: um ciclo a cada %d minutos. Ctrl+C para parar.", intervalo)
        primeiro = True
        while True:
            inicio = datetime.now()
            try:
                cfg = carregar_config(cfg.caminho)  # pega edições do config/mensagens padrão sem reiniciar
                if dentro_da_janela(cfg.janela):
                    Agente(cfg, db=db).executar_ciclo(aviso_inicial=primeiro)
                    primeiro = False
                else:
                    log.info("Fora do horário de funcionamento (%s); pulando este ciclo.", cfg.janela)
            except anthropic.AuthenticationError:
                log.error("Chave da API do Claude inválida. Confira ANTHROPIC_API_KEY no arquivo .env.")
                raise SystemExit(1)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log.exception("Ciclo falhou: %s", e)
            proximo = inicio + timedelta(minutes=intervalo)
            log.info("Próximo ciclo às %s", proximo.strftime("%H:%M"))
            while datetime.now() < proximo:
                time.sleep(1)


def cmd_login(args: argparse.Namespace, cfg: Config) -> None:
    from .navegador import Navegador

    perfis = sorted({l.perfil for l in cfg.lojas} | ({cfg.whatsapp["perfil"]} if cfg.whatsapp["ativo"] and
                                                     cfg.whatsapp["metodo"] == "web" else set()))
    if args.perfil:
        perfis = [args.perfil]
    for perfil in perfis:
        with Navegador({**cfg.navegador, "invisivel": False}) as nav:
            urls = [c.url for l in cfg.lojas if l.perfil == perfil for c in l.canais if c.url]
            if cfg.whatsapp["ativo"] and cfg.whatsapp["metodo"] == "web" and cfg.whatsapp["perfil"] == perfil:
                urls.append("https://web.whatsapp.com/")
            for url in dict.fromkeys(urls):
                p = nav.nova_pagina(perfil)
                try:
                    p.goto(url, wait_until="domcontentloaded", timeout=60_000)
                except Exception as e:
                    print(f"  (não abriu {url}: {e})")
            lojas = ", ".join(l.nome for l in cfg.lojas if l.perfil == perfil) or "-"
            print(f"\nPerfil '{perfil}' aberto (lojas: {lojas}).")
            print("Faça login em cada aba (e leia o QR code do WhatsApp Web, se aparecer).")
            print("Marque 'manter conectado' quando houver essa opção.")
            input("Quando terminar, aperte Enter aqui para salvar e fechar... ")


def cmd_calibrar(args: argparse.Namespace, cfg: Config) -> None:
    from .calibrador import calibrar
    from .cerebro import Cerebro
    calibrar(cfg, args.loja, args.canal, Cerebro(cfg.ia, cfg.respostas))


def cmd_simular(args: argparse.Namespace, cfg: Config) -> None:
    """Testa a IA sem abrir o navegador: mostra o que ela faria com uma mensagem de cliente."""
    from . import seguranca
    from .cerebro import Cerebro
    from .conhecimento import BaseConhecimento
    from .modelos import Conversa, Mensagem

    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    db.sincronizar_padroes(cfg.mensagens_padrao)
    loja = cfg.loja(args.loja)
    canal = next((c for c in loja.canais if c.nome == args.canal), loja.canais[0])
    msgs = [Mensagem("cliente", t) for t in args.mensagem]
    conversa = Conversa(loja.id, canal.nome, canal.layout, "simulacao", "cliente_teste", args.produto or "", "",
                        msgs, msgs)
    cerebro = Cerebro(cfg.ia, cfg.respostas)
    d = cerebro.decidir(loja, canal, conversa, db.padroes_para(loja.id, loja.plataforma),
                        db.relevantes(conversa.texto_pendente, loja.id, loja.plataforma, conversa.produto))
    print(f"\nAção: {d.acao.upper()}   (confiança {d.confianca:.2f})")
    if d.resposta:
        print(f"Resposta: {d.resposta}")
        problemas = seguranca.verificar(d.resposta, canal.limite_caracteres)
        if problemas:
            print(f"⚠ Seria barrada pela trava de segurança: {'; '.join(problemas)}")
    print(f"Motivo: {d.motivo}\nResumo: {d.resumo_pergunta}\nUsou: {', '.join(d.conhecimento_usado) or '-'}")


def cmd_testar_whatsapp(args: argparse.Namespace, cfg: Config) -> None:
    from .conhecimento import BaseConhecimento
    from .navegador import Navegador
    from .whatsapp import WhatsAppCloudAPI, WhatsAppWeb, texto_simples

    if not cfg.whatsapp["ativo"]:
        raise SystemExit("O WhatsApp está desativado no config.yaml (whatsapp.ativo: false).")
    if args.ida_e_volta:
        _testar_ida_e_volta(args, cfg)
        return
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    if cfg.whatsapp["metodo"] == "cloud_api":
        WhatsAppCloudAPI(cfg.whatsapp["numero_dono"], cfg.whatsapp["cloud_api"]).enviar(
            texto_simples("Teste: se você recebeu isto, o WhatsApp está configurado ✅"))
        print("Mensagem de teste enviada pela Cloud API.")
        return
    with Navegador(cfg.navegador) as nav:
        wa = WhatsAppWeb(nav.nova_pagina(cfg.whatsapp["perfil"]), cfg.whatsapp["numero_dono"], db,
                         cfg.whatsapp.get("seletores"))
        wa.enviar(texto_simples("Teste: se você recebeu isto, o WhatsApp está configurado ✅\n"
                                "Mande #ajuda para ver os comandos."))
        msgs = wa._mensagens_na_tela()
        print(f"Mensagem enviada. Li {len(msgs)} mensagens nesse chat; últimas:")
        for m in msgs[-5:]:
            print(f"  - {m.texto[:100]}")


def _testar_ida_e_volta(args: argparse.Namespace, cfg: Config) -> None:
    from .ciclo import Agente
    from .navegador import Navegador
    from .teste_whatsapp import teste_ida_e_volta

    loja = cfg.loja(args.loja) if args.loja else cfg.lojas[0]
    with trava(cfg):
        agente = Agente(cfg)
        agente.db.sincronizar_padroes(cfg.mensagens_padrao)
        with Navegador(cfg.navegador) as nav:
            agente.nav = nav
            agente.wa = agente._criar_whatsapp(nav)
            r = teste_ida_e_volta(agente, loja, args.pergunta, args.produto, args.minutos,
                                  manter_aprendizado=args.manter_aprendizado)
            agente.nav = None
    print("\n🎉 Teste de WhatsApp concluído com sucesso." if r.status == "respondido" else
          "\nTeste não concluído (veja as mensagens acima).")


def cmd_pendentes(args: argparse.Namespace, cfg: Config) -> None:
    from .conhecimento import BaseConhecimento
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    pend = db.escalonamentos(None if args.todos else "pendente")
    if not pend:
        print("Nenhuma pergunta aguardando você.")
    for e in pend:
        print(f"#{e.codigo}  [{e.status}]  {e.criado_em}  {e.loja_id}/{e.canal}  {e.cliente or ''}\n    {e.pergunta}")


def cmd_responder(args: argparse.Namespace, cfg: Config) -> None:
    from .ciclo import Agente
    from .navegador import Navegador
    with trava(cfg):
        agente = Agente(cfg)
        with Navegador(cfg.navegador) as nav:
            agente.nav = nav
            try:
                agente.wa = agente._criar_whatsapp(nav) if cfg.whatsapp["metodo"] == "cloud_api" else agente.wa
            except Exception:
                pass
            ok = agente.resposta_do_dono(args.codigo.lstrip("#").upper(), args.texto)
            agente.nav = None
    print("Resposta enviada ✅" if ok else "Não foi possível enviar (veja as mensagens acima).")


def cmd_ensinar(args: argparse.Namespace, cfg: Config) -> None:
    from .conhecimento import BaseConhecimento
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    if args.loja:
        cfg.loja(args.loja)
    item_id = db.adicionar_conhecimento(args.pergunta, args.resposta, origem="dono", loja_id=args.loja or None,
                                        produto=args.produto or None)
    print(f"Aprendido (K{item_id}).")


def cmd_conhecimento(args: argparse.Namespace, cfg: Config) -> None:
    from .conhecimento import BaseConhecimento
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    db.sincronizar_padroes(cfg.mensagens_padrao)
    if args.remover:
        print("Removido." if db.remover_conhecimento(args.remover) else "Não encontrado.")
        return
    if args.exportar:
        Path(args.exportar).write_text(db.exportar(), encoding="utf-8")
        print(f"Exportado para {args.exportar}")
        return
    for i in db.listar_conhecimento(incluir_padrao=args.todos):
        escopo = i.loja_id or "todas as lojas"
        produto = f" | produto: {i.produto}" if i.produto else ""
        print(f"[{i.rotulo()}] ({i.origem}, {escopo}{produto}, usado {i.usos}x)\n   P: {i.pergunta}\n   R: {i.resposta}")


def cmd_relatorio(args: argparse.Namespace, cfg: Config) -> None:
    from .conhecimento import BaseConhecimento
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    print(f"Hoje: {db.resumo_hoje()}\n")
    for r in reversed(db.ultimas_interacoes(args.n)):
        print(f"{r['criado_em']}  {r['loja_id']}/{r['canal']}  {r['cliente'] or ''}  [{r['status']}/{r['acao']}]")
        print(f"   cliente: {(r['pergunta'] or '')[:150]}")
        if r["resposta"]:
            print(f"   agente:  {r['resposta'][:150]}")
        if r["motivo"]:
            print(f"   motivo:  {r['motivo'][:150]}")


def montar_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m agente", description="Agente de atendimento para marketplaces")
    p.add_argument("--config", default="config.yaml", help="arquivo de configuração (padrão: config.yaml)")
    p.add_argument("-v", "--verboso", action="store_true", help="mostra detalhes de depuração")
    sub = p.add_subparsers(dest="comando", required=True)

    s = sub.add_parser("rodar", help="roda para sempre, um ciclo a cada N minutos")
    s.add_argument("--intervalo", type=int, help="minutos entre ciclos (padrão: do config)")
    s.set_defaults(func=cmd_rodar)
    s = sub.add_parser("ciclo", help="roda um único ciclo e sai")
    s.add_argument("--loja", action="append", help="só esta loja (pode repetir; vale mesmo se estiver ativo: false)")
    s.set_defaults(func=cmd_ciclo)

    s = sub.add_parser("login", help="abre o Chrome para você fazer login nas lojas e no WhatsApp Web")
    s.add_argument("--perfil", help="só este perfil")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("calibrar", help="ensina o agente a ler a página de chat/perguntas de uma loja")
    s.add_argument("--loja", required=True)
    s.add_argument("--canal")
    s.set_defaults(func=cmd_calibrar)

    s = sub.add_parser("simular", help="testa a IA com uma mensagem de cliente (sem navegador)")
    s.add_argument("--loja", required=True)
    s.add_argument("--canal")
    s.add_argument("--produto")
    s.add_argument("mensagem", nargs="+", help="mensagem(ns) do cliente")
    s.set_defaults(func=cmd_simular)

    s = sub.add_parser("testar-whatsapp", help="testa o WhatsApp (envio simples ou ida e volta completa)")
    s.add_argument("--ida-e-volta", action="store_true",
                   help="manda uma pergunta falsa, espera sua resposta no WhatsApp e mostra o que o agente faria")
    s.add_argument("--loja", help="loja usada no teste (padrão: a primeira do config)")
    s.add_argument("--pergunta", default="Boa tarde! Esse produto serve para quem tem o pé largo?")
    s.add_argument("--produto", default="Produto de teste")
    s.add_argument("--minutos", type=float, default=5, help="quanto tempo esperar sua resposta (padrão 5)")
    s.add_argument("--manter-aprendizado", action="store_true", help="guarda o que for aprendido no teste")
    s.set_defaults(func=cmd_testar_whatsapp)

    s = sub.add_parser("pendentes", help="lista perguntas aguardando sua resposta")
    s.add_argument("--todos", action="store_true", help="inclui as já respondidas")
    s.set_defaults(func=cmd_pendentes)

    s = sub.add_parser("responder", help="responde uma pergunta escalada pelo terminal")
    s.add_argument("codigo")
    s.add_argument("texto")
    s.set_defaults(func=cmd_responder)

    s = sub.add_parser("ensinar", help="ensina uma pergunta/resposta ao agente")
    s.add_argument("pergunta")
    s.add_argument("resposta")
    s.add_argument("--loja", help="vale só para esta loja")
    s.add_argument("--produto", help="vale só para este produto")
    s.set_defaults(func=cmd_ensinar)

    s = sub.add_parser("conhecimento", help="lista o que o agente aprendeu")
    s.add_argument("--todos", action="store_true", help="inclui as mensagens padrão")
    s.add_argument("--remover", type=int, metavar="ID", help="remove o item K<ID>")
    s.add_argument("--exportar", metavar="ARQUIVO.json")
    s.set_defaults(func=cmd_conhecimento)

    s = sub.add_parser("relatorio", help="últimas conversas tratadas")
    s.add_argument("-n", type=int, default=30)
    s.set_defaults(func=cmd_relatorio)
    return p


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # emojis no terminal do Windows
        except Exception:
            pass
    args = montar_parser().parse_args(argv)
    carregar_env(Path(args.config).resolve().parent / ".env")
    try:
        cfg = carregar_config(args.config)
    except ErroConfig as e:
        configurar_log(None, args.verboso)
        raise SystemExit(f"Erro no config: {e}")
    configurar_log(cfg, args.verboso)
    try:
        args.func(args, cfg)
    except KeyboardInterrupt:
        print("\nEncerrado.")
