"""Testa a leitura/envio em páginas falsas que imitam um chat e uma lista de perguntas."""
from __future__ import annotations

import pytest

from agente.config import carregar_config
from agente.navegador import Navegador
from agente.plataformas import AdaptadorChat, AdaptadorPerguntas, SeletoresNaoCalibrados, criar_adaptador

from .conftest import SELETORES_CHAT


def _loja_canal(cfg, loja_id):
    loja = cfg.loja(loja_id)
    return loja, loja.canais[0]


def test_chat_le_pendentes_e_responde(pasta_config):
    cfg = carregar_config(pasta_config())
    loja, canal = _loja_canal(cfg, "shopee_teste")
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina(loja.perfil)
        ad = criar_adaptador(loja, canal, pagina)
        assert isinstance(ad, AdaptadorChat)
        vistas = []
        for conversa in ad.listar_pendentes():
            vistas.append(conversa)
            if conversa.cliente == "Maria Souza":
                assert conversa.produto == "Camiseta Básica Algodão"
                assert [m.texto for m in conversa.pendentes] == ["Quando meu pedido vai ser enviado?"]
                assert conversa.mensagens[0].autor == "loja"
                assert ad.responder(conversa, "Olá! Postamos em até 2 dias úteis.\nQualquer dúvida estamos aqui.")
        nomes = [c.cliente for c in vistas]
        # Ana Lima não tem mensagem nova; a ordem da lista muda depois da resposta e mesmo assim joao é lido
        assert nomes == ["Maria Souza", "joao_123"]
        joao = vistas[1]
        assert [m.texto for m in joao.pendentes] == ["Oi", "Esse tênis serve em pé largo?"]
        assert pagina.evaluate("window.enviadas") == 1


def test_chat_autor_pela_posicao_sem_classes(pasta_config):
    sel = {**SELETORES_CHAT, "mensagem_cliente": "", "nao_lida": ""}
    cfg = carregar_config(pasta_config(chat_query="classes=0", seletores_chat=sel))
    loja, canal = _loja_canal(cfg, "shopee_teste")
    with Navegador(cfg.navegador) as nav:
        ad = criar_adaptador(loja, canal, nav.nova_pagina(loja.perfil))
        conversas = {c.cliente: c for c in ad.listar_pendentes()}
    # sem o seletor de "não lida", abre todas e só devolve as que terminam com mensagem do cliente
    assert set(conversas) == {"Maria Souza", "joao_123"}
    assert [m.autor for m in conversas["Maria Souza"].mensagens] == ["loja", "cliente"]


def test_chat_reabrir_pelo_nome(pasta_config):
    cfg = carregar_config(pasta_config())
    loja, canal = _loja_canal(cfg, "shopee_teste")
    with Navegador(cfg.navegador) as nav:
        ad = criar_adaptador(loja, canal, nav.nova_pagina(loja.perfil))
        conversa = ad.reabrir("joao_123", None, "joao_123")
        assert conversa is not None and conversa.cliente == "joao_123"
        assert ad.responder(conversa, "Serve sim! A forma é larga.")


def test_perguntas_lista_e_responde(pasta_config):
    cfg = carregar_config(pasta_config())
    loja, canal = _loja_canal(cfg, "ml_teste")
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina(loja.perfil)
        ad = criar_adaptador(loja, canal, pagina)
        assert isinstance(ad, AdaptadorPerguntas)
        perguntas = []
        for conversa in ad.listar_pendentes():
            perguntas.append(conversa.extra["pergunta"])
            if "garantia" in conversa.extra["pergunta"]:
                assert conversa.produto == "Fone Bluetooth X200"
                assert ad.responder(conversa, "Sim, 90 dias de garantia.")
        assert perguntas == ["Tem garantia?", "Serve no iPhone 15 Pro Max?"]
        assert pagina.locator("#respondidas").evaluate("e => e.textContent") == \
            "Tem garantia? => Sim, 90 dias de garantia."
        reaberta = ad.reabrir(conversa.chave, None, None)
        assert reaberta is not None and reaberta.extra["pergunta"] == "Serve no iPhone 15 Pro Max?"


def test_sem_calibracao_avisa(pasta_config):
    cfg = carregar_config(pasta_config())
    loja, canal = _loja_canal(cfg, "shopee_teste")
    canal.seletores["item_conversa"] = ""
    with pytest.raises(SeletoresNaoCalibrados):
        criar_adaptador(loja, canal, None)  # type: ignore[arg-type]
