"""Testa o formato das chamadas à API do Claude (com cliente falso) e a calibração na página de teste."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agente.calibrador import capturar_dom, validar
from agente.cerebro import BETA_FALLBACK, Cerebro, ErroIA
from agente.config import carregar_config
from agente.conhecimento import BaseConhecimento
from agente.modelos import Conversa, Mensagem
from agente.navegador import Navegador

from .conftest import SELETORES_CHAT


class ClienteFalso:
    def __init__(self, saida: dict, stop_reason: str = "end_turn"):
        self.pedidos: list[dict] = []
        resposta = SimpleNamespace(
            stop_reason=stop_reason,
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(saida))],
            usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=80),
        )
        criar = lambda **kw: (self.pedidos.append(kw), resposta)[1]  # noqa: E731
        self.messages = SimpleNamespace(create=criar)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=criar))


def _conversa():
    msgs = [Mensagem("loja", "Olá!"), Mensagem("cliente", "Quando envia?")]
    return Conversa("shopee_teste", "chat", "chat", "maria", "Maria", "Camiseta", "", msgs, msgs[1:])


def test_decidir_monta_pedido_e_aplica_confianca_minima(pasta_config, tmp_path):
    cfg = carregar_config(pasta_config())
    db = BaseConhecimento(tmp_path / "t.db")
    db.sincronizar_padroes(cfg.mensagens_padrao)
    loja = cfg.loja("shopee_teste")
    cliente = ClienteFalso({"acao": "responder", "resposta": "Postamos em 2 dias.", "confianca": 0.5,
                            "motivo": "m", "resumo_pergunta": "prazo", "conhecimento_usado": []})
    cerebro = Cerebro(cfg.ia, cfg.respostas, cliente=cliente)
    d = cerebro.decidir(loja, loja.canais[0], _conversa(), db.padroes_para(loja.id, "shopee"), [])
    assert d.acao == "escalar" and "confiança baixa" in d.motivo  # 0.5 < 0.75

    pedido = cliente.pedidos[0]
    assert pedido["model"] == "claude-opus-5-5"
    assert pedido["betas"] == [BETA_FALLBACK] and pedido["fallbacks"] == "default"
    assert pedido["output_config"]["effort"] == "low"
    assert pedido["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in pedido and "temperature" not in pedido
    assert pedido["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "padrao:prazo_postagem" in pedido["system"][-1]["text"]
    assert "<mensagens_cliente>\n- Quando envia?\n</mensagens_cliente>" in pedido["messages"][0]["content"]
    assert cerebro.uso_tokens["cache_lido"] == 80


def test_modelo_sem_fallback_usa_endpoint_normal(pasta_config):
    cfg = carregar_config(pasta_config())
    cliente = ClienteFalso({"acao": "ignorar", "resposta": "", "confianca": 1, "motivo": "aviso automático",
                            "resumo_pergunta": "", "conhecimento_usado": []})
    cerebro = Cerebro({**cfg.ia, "modelo": "claude-haiku-5-5"}, cfg.respostas, cliente=cliente)
    loja = cfg.loja("shopee_teste")
    assert cerebro.decidir(loja, loja.canais[0], _conversa(), [], []).acao == "ignorar"
    assert "fallbacks" not in cliente.pedidos[0]


def test_recusa_vira_erro(pasta_config):
    cfg = carregar_config(pasta_config())
    cerebro = Cerebro(cfg.ia, cfg.respostas, cliente=ClienteFalso({}, stop_reason="refusal"))
    loja = cfg.loja("shopee_teste")
    with pytest.raises(ErroIA):
        cerebro.decidir(loja, loja.canais[0], _conversa(), [], [])


def test_calibrador_captura_e_valida(pasta_config):
    cfg = carregar_config(pasta_config())
    loja = cfg.loja("shopee_teste")
    canal = loja.canais[0]
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina(loja.perfil)
        pagina.goto(canal.url)
        pagina.click("text=Maria Souza")
        dom = capturar_dom(pagina)
        assert 'class="conv"' in dom and "Quando meu pedido vai ser enviado?" in dom
        assert "<script" not in dom
        ok, relatorio = validar(loja, canal, pagina, SELETORES_CHAT)
        assert ok, relatorio
        texto = "\n".join(relatorio)
        assert "[CLIENTE] Quando meu pedido vai ser enviado?" in texto
        ok, _ = validar(loja, canal, pagina, {**SELETORES_CHAT, "item_conversa": ".nao-existe"})
        assert not ok
