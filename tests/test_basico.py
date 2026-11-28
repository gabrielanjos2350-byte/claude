from __future__ import annotations

from datetime import datetime

from agente import seguranca
from agente.cli import dentro_da_janela
from agente.config import carregar_config
from agente.conhecimento import BaseConhecimento
from agente.util import normalizar, similaridade


def test_normalizar_e_similaridade():
    assert normalizar("Olá, Você TEM em estoque?") == "ola voce tem em estoque"
    assert similaridade("serve em pé largo?", "Esse tênis serve para pé largo") > similaridade(
        "serve em pé largo?", "qual o prazo de entrega")


def test_trava_bloqueia_contato_externo():
    assert seguranca.verificar("Me chama no WhatsApp (11) 98765-4321", 1000)
    assert seguranca.verificar("Veja em https://minhaloja.com", 1000)
    assert seguranca.verificar("manda um email para loja@gmail.com", 1000)
    assert seguranca.verificar("Faz um pix direto pra gente que sai mais barato", 1000)
    assert seguranca.verificar("x" * 50, 10)
    assert seguranca.verificar("   ", 100) == ["resposta vazia"]


def test_trava_permite_resposta_normal():
    ok = "Olá! Postamos em até 2 dias úteis. O pagamento por Pix pode ser feito no checkout do app 😊"
    assert seguranca.verificar(ok, 1000) == []


def test_janela_funcionamento():
    janela = {"inicio": "07:00", "fim": "23:00"}
    assert dentro_da_janela(janela, datetime(2026, 1, 1, 12, 0))
    assert not dentro_da_janela(janela, datetime(2026, 1, 1, 3, 0))
    noturna = {"inicio": "22:00", "fim": "06:00"}
    assert dentro_da_janela(noturna, datetime(2026, 1, 1, 23, 30))
    assert not dentro_da_janela(noturna, datetime(2026, 1, 1, 12, 0))
    assert dentro_da_janela(None)


def test_config_mescla_calibracao(pasta_config):
    cfg = carregar_config(pasta_config())
    loja = cfg.loja("shopee_teste")
    chat = loja.canais[0]
    assert chat.calibrado()
    assert chat.seletores["item_conversa"] == ".conv"
    assert chat.url.startswith("file://")
    ml = cfg.loja("ml_teste").canais[0]
    assert ml.layout == "perguntas" and not ml.aceita_aguarde
    assert len(cfg.mensagens_padrao) >= 5


def test_config_exemplo_e_valido(tmp_path):
    import shutil
    from pathlib import Path
    raiz = Path(__file__).resolve().parent.parent
    shutil.copy(raiz / "config.exemplo.yaml", tmp_path / "config.yaml")
    shutil.copy(raiz / "mensagens_padrao.yaml", tmp_path / "mensagens_padrao.yaml")
    cfg = carregar_config(tmp_path / "config.yaml")
    assert {l.plataforma for l in cfg.lojas} == {"shopee", "mercadolivre", "tiktokshop", "shein"}
    assert cfg.modo_simulacao is True
    assert not cfg.loja("shopee_principal").canais[0].calibrado()


def test_conhecimento(tmp_path):
    db = BaseConhecimento(tmp_path / "t.db")
    n = db.sincronizar_padroes([
        {"id": "prazo", "quando": "prazo de envio", "resposta": "2 dias"},
        {"id": "ml", "quando": "garantia", "resposta": "90 dias", "plataformas": ["mercadolivre"]},
    ])
    assert n == 2
    assert {i.rotulo() for i in db.padroes_para("x", "shopee")} == {"padrao:prazo"}
    assert len(db.padroes_para("x", "mercadolivre")) == 2

    k1 = db.adicionar_conhecimento("O tênis serve em pé largo?", "Sim, forma larga.", loja_id="x",
                                   produto="Tênis Runner")
    db.adicionar_conhecimento("Qual o material da camiseta?", "100% algodão.", loja_id="x")
    db.adicionar_conhecimento("Faz entrega em Manaus?", "Sim.", loja_id="outra")
    rel = db.relevantes("esse tenis serve pra pe largo", "x", "shopee", produto="Tênis Runner 42")
    assert rel[0].id == k1
    assert all(i.loja_id != "outra" for i in rel)
    # pergunta repetida atualiza em vez de duplicar
    assert db.adicionar_conhecimento("o tênis serve em pé largo", "Serve sim!", loja_id="x",
                                     produto="Tênis Runner") == k1

    # removida do YAML -> desativada
    db.sincronizar_padroes([{"id": "prazo", "quando": "prazo", "resposta": "3 dias"}])
    assert [i.resposta for i in db.padroes_para("x", "mercadolivre")] == ["3 dias"]


def test_escalonamento_ciclo_de_vida(tmp_path):
    db = BaseConhecimento(tmp_path / "t.db")
    codigo = db.criar_escalonamento("loja", "chat", "joao", None, "joao", "Tênis", "serve pé largo?", "ctx", "h1")
    assert len(codigo) == 4
    assert db.escalonamento_aberto_da_conversa("loja", "chat", "joao").codigo == codigo
    db.atualizar_escalonamento(codigo, status="respondido")
    assert db.escalonamento_aberto_da_conversa("loja", "chat", "joao") is None
    assert db.escalonamento(codigo.lower()).status == "respondido"

    assert not db.ja_tratada("h1")
    db.registrar_interacao("loja", "chat", "joao", "joao", "h1", "p", "responder", "r", 0.9, "m", "erro")
    assert not db.ja_tratada("h1")
    assert db.clientes_para_revisitar("loja", "chat") == {"joao"}
    db.registrar_interacao("loja", "chat", "joao", "joao", "h1", "p", "responder", "r", 0.9, "m", "enviado")
    assert db.ja_tratada("h1")
    assert db.clientes_para_revisitar("loja", "chat") == set()
