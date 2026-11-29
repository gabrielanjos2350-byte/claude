"""Testa o ciclo completo: responder, escalar para o WhatsApp, receber a resposta do dono e aprender."""
from __future__ import annotations

from agente.ciclo import Agente
from agente.config import carregar_config
from agente.conhecimento import BaseConhecimento
from agente.modelos import Decisao, RespostaDono
from agente.navegador import Navegador
from agente.whatsapp import MensagemDono, WhatsAppBase, WhatsAppWeb, texto_escalonamento

from .conftest import url_fixture


class CerebroFalso:
    """Substitui a IA: decide por palavras-chave, para o teste não depender da API."""

    def __init__(self):
        self.uso_tokens = {"entrada": 0, "saida": 0, "cache_lido": 0}
        self.chamadas = []

    def decidir(self, loja, canal, conversa, padroes, aprendidos, escalonamento_aberto=None):
        texto = conversa.texto_pendente.lower()
        self.chamadas.append((conversa.cliente, texto, [a.pergunta for a in aprendidos]))
        if "enviado" in texto:
            return Decisao("responder", "Olá! Postamos em até 2 dias úteis 😊", 0.95, "padrão de prazo",
                           "prazo de envio", ["padrao:prazo_postagem"])
        if "garantia" in texto:
            return Decisao("responder", "Me chama no WhatsApp 11 98888-7777", 0.9, "teste da trava", "garantia", [])
        return Decisao("escalar", "", 0.2, "não sei sobre o produto", "quer saber se serve em pé largo", [])

    def formular_resposta_do_dono(self, esc, resposta_dono, loja):
        return RespostaDono(f"Olá! {resposta_dono}", True, "O tênis serve em pé largo?", resposta_dono, True, False)


class WhatsAppFalso(WhatsAppBase):
    def __init__(self):
        self.enviadas: list[str] = []
        self.caixa: list[MensagemDono] = []

    def enviar(self, texto):
        self.enviadas.append(texto)

    def ler_respostas(self):
        novas, self.caixa = self.caixa, []
        return novas


def _agente(cfg, db, wa, cerebro):
    agente = Agente(cfg, cerebro=cerebro, db=db)
    agente._criar_whatsapp = lambda nav: wa  # type: ignore[method-assign]
    return agente


def test_ciclo_completo_com_aprendizado(pasta_config):
    cfg = carregar_config(pasta_config(simulacao=False))
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    wa, cerebro = WhatsAppFalso(), CerebroFalso()

    # ---- ciclo 1: responde Maria, escala joao, ML: escala a pergunta do iPhone e barra a resposta com telefone
    stats = _agente(cfg, db, wa, cerebro).executar_ciclo()
    assert stats["respondidas"] == 1
    assert stats["escaladas"] == 3  # joao + 2 perguntas do ML (uma barrada pela trava de segurança)
    pend = db.escalonamentos("pendente")
    joao = next(e for e in pend if e.cliente == "joao_123")
    assert any(f"#{joao.codigo}" in m for m in wa.enviadas)
    barrada = next(e for e in pend if "garantia" in e.pergunta)
    assert barrada is not None
    assert any("trava de segurança" in m for m in wa.enviadas)

    # ---- o dono responde no WhatsApp
    wa.caixa.append(MensagemDono(id="1", texto=f"#{joao.codigo} Serve sim, a forma é bem larga."))
    wa.caixa.append(MensagemDono(id="2", texto="#aprender Vocês vendem no atacado? = Não, só varejo."))
    cerebro.chamadas.clear()

    # ---- ciclo 2: entrega a resposta ao cliente, aprende, e não repete as conversas já tratadas
    stats = _agente(cfg, db, wa, cerebro).executar_ciclo()
    assert stats["respostas_do_dono"] == 1
    assert db.escalonamento(joao.codigo).status == "respondido"
    assert cerebro.chamadas == []  # nada novo para a IA decidir
    aprendidas = {i.pergunta: i for i in db.listar_conhecimento(incluir_padrao=False)}
    assert aprendidas["O tênis serve em pé largo?"].produto == "Tênis Runner 42"
    assert aprendidas["O tênis serve em pé largo?"].loja_id == "shopee_teste"
    assert "Vocês vendem no atacado?" in aprendidas
    assert any(m.startswith("🤖") and f"✅ #{joao.codigo}" in m for m in wa.enviadas)


def test_modo_simulacao_nao_envia(pasta_config):
    cfg = carregar_config(pasta_config(simulacao=True))
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    wa = WhatsAppFalso()
    stats = _agente(cfg, db, wa, CerebroFalso()).executar_ciclo()
    assert stats["simuladas"] == 4
    assert stats["respondidas"] == 0 and stats["escaladas"] == 0
    assert wa.enviadas == []
    assert db.escalonamentos("pendente") == []


def test_comandos_do_dono(pasta_config):
    cfg = carregar_config(pasta_config())
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    wa = WhatsAppFalso()
    agente = _agente(cfg, db, wa, CerebroFalso())
    agente.wa = wa
    agente.comando_do_dono("#pausar")
    assert db.obter_estado("pausado") == "1"
    agente.comando_do_dono("#retomar")
    assert db.obter_estado("pausado") == "0"
    codigo = db.criar_escalonamento("shopee_teste", "chat", "x", None, "x", "", "pergunta", "ctx", "h")
    agente.comando_do_dono(f"#ignorar {codigo}")
    assert db.escalonamento(codigo).status == "ignorado"
    agente.comando_do_dono("#ZZZZ resposta")
    assert "Não encontrei" in wa.enviadas[-1]
    agente.comando_do_dono("#qualquer coisa")
    assert "Não entendi" in wa.enviadas[-1]


def test_whatsapp_web_envia_e_le_respostas(pasta_config):
    cfg = carregar_config(pasta_config())
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina("teste")
        wa = WhatsAppWeb(pagina, "5511999999999", db)
        wa.URL = url_fixture("whatsapp.html") + "?phone={numero}"
        # 1ª leitura: só registra o histórico antigo (não executa comandos velhos)
        assert wa.ler_respostas() == []
        aviso = texto_escalonamento("K7P2", "Loja", "Shopee", "chat", "joao", "Tênis", "serve?", "resumo", "motivo")
        wa.enviar(aviso)
        assert wa.ler_respostas() == []  # a própria mensagem (com 🤖 virando <img>) é ignorada
        pagina.evaluate("addIn('#K7P2 Serve sim')")
        pagina.evaluate("addIn('Serve sim, pode comprar', '🤖 *Agente de Atendimento* código *#Q9RT*')")
        pagina.evaluate("addIn('ok obrigado')")
        respostas = [m.texto for m in wa.ler_respostas()]
        assert respostas == ["#K7P2 Serve sim", "#Q9RT Serve sim, pode comprar"]
        assert wa.ler_respostas() == []  # não lê duas vezes


def test_teste_ida_e_volta_do_whatsapp(pasta_config):
    from agente.teste_whatsapp import teste_ida_e_volta

    cfg = carregar_config(pasta_config(simulacao=False))
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    agente = Agente(cfg, cerebro=CerebroFalso(), db=db)
    saida: list[str] = []
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina("teste")
        wa = WhatsAppWeb(pagina, "5511999999999", db)
        wa.URL = url_fixture("whatsapp.html") + "?phone={numero}"
        agente.nav, agente.wa = nav, wa

        def dono_responde(codigo):
            pagina.evaluate("addIn('#ZZZZ mensagem que não é do teste')")
            pagina.evaluate(f"addIn('#{codigo.lower()} Serve sim, a forma é larga')")

        r = teste_ida_e_volta(agente, cfg.loja("shopee_teste"), "Serve em pé largo?", minutos=0.5, intervalo_s=0.3,
                              ao_enviar=dono_responde, mostrar=saida.append)
        assert r.status == "respondido"
        assert r.resposta_cliente == "Olá! Serve sim, a forma é larga"
        assert [i.pergunta for i in r.aprendido] == ["O tênis serve em pé largo?"]
        assert db.listar_conhecimento(incluir_padrao=False) == []  # teste não deixa lixo no conhecimento
        assert agente.simulacao is False  # volta ao modo original
        textos = [m.texto for m in wa._mensagens_na_tela()]
        assert any("(simulação)" in t and f"#{r.codigo}" in t for t in textos)
        # a mensagem que não era do teste volta para a fila do ciclo normal
        assert [m.texto for m in wa.ler_respostas()] == ["#ZZZZ mensagem que não é do teste"]


def test_aviso_quando_o_agente_liga_de_novo(pasta_config):
    cfg = carregar_config(pasta_config(simulacao=True))
    db = BaseConhecimento(cfg.pasta_dados / "agente.db")
    db.criar_escalonamento("shopee_teste", "chat", "x", None, "x", "", "pergunta antiga", "ctx", "h")
    db.definir_estado("pausado", "1")  # estado salvo antes de desligar o computador
    wa = WhatsAppFalso()
    _agente(cfg, db, wa, CerebroFalso()).executar_ciclo(aviso_inicial=True)
    aviso = next(m for m in wa.enviadas if "Agente ligado" in m)
    assert "PAUSADO" in aviso and "Perguntas aguardando você: 1." in aviso
    wa.enviadas.clear()
    _agente(cfg, db, wa, CerebroFalso()).executar_ciclo()  # ciclos seguintes não repetem o aviso
    assert not any("Agente ligado" in m for m in wa.enviadas)
