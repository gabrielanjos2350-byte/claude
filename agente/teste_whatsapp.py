"""Teste de ida e volta do WhatsApp, sem precisar de nenhuma loja calibrada.

1. Manda para o seu WhatsApp uma pergunta de cliente FALSA, com um código (#XXXX).
2. Espera você responder pelo WhatsApp (#XXXX sua resposta).
3. Mostra a mensagem que seria enviada ao cliente e o que o agente aprendeu.

Nada é enviado para nenhum marketplace: o teste roda sempre em modo simulação.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable

from .ciclo import Agente
from .config import Loja
from .conhecimento import ItemConhecimento
from .util import gerar_codigo
from .whatsapp import WhatsAppCloudAPI, texto_escalonamento

log = logging.getLogger(__name__)


@dataclass
class ResultadoTeste:
    codigo: str
    enviado: bool = False
    status: str = "pendente"
    resposta_dono: str | None = None
    resposta_cliente: str | None = None
    aprendido: list[ItemConhecimento] = field(default_factory=list)


def teste_ida_e_volta(agente: Agente, loja: Loja, pergunta: str, produto: str = "Produto de teste",
                      minutos: float = 5, intervalo_s: float = 10, manter_aprendizado: bool = False,
                      ao_enviar: Callable[[str], None] | None = None,
                      mostrar: Callable[[str], None] = print) -> ResultadoTeste:
    db, wa = agente.db, agente.wa
    canal = loja.canais[0]

    wa.ler_respostas()  # registra o histórico antigo, para não confundir com a resposta do teste
    ids_antes = {i.id for i in db.listar_conhecimento(incluir_padrao=False)}
    codigo = db.criar_escalonamento(loja.id, canal.nome, f"teste:{gerar_codigo(8)}", None, "cliente_teste",
                                    produto, pergunta, f"CLIENTE: {pergunta}", "teste")
    resultado = ResultadoTeste(codigo=codigo)
    wa.enviar(texto_escalonamento(
        codigo, loja.nome, loja.nome_plataforma, canal.nome, "cliente_teste", produto, pergunta, pergunta,
        "isto é um TESTE do agente — nenhum cliente real vai receber nada"))
    resultado.enviado = True
    mostrar(f"✅ Pergunta de teste enviada ao WhatsApp {agente.cfg.whatsapp['numero_dono']} com o código #{codigo}.")
    if ao_enviar:
        ao_enviar(codigo)

    if isinstance(wa, WhatsAppCloudAPI):
        mostrar("Com a Cloud API o agente não lê respostas. Para concluir o teste rode:\n"
                f"  python -m agente responder {codigo} \"sua resposta\"")
        return resultado

    mostrar(f"Agora responda pelo WhatsApp, por exemplo:  #{codigo} Serve sim, a forma é larga")
    mostrar(f"Aguardando sua resposta por até {minutos:g} minutos (confiro a cada {intervalo_s:g}s)...")
    simulacao_original = agente.simulacao
    agente.simulacao = True  # garante que nada vai para marketplace
    try:
        limite = time.time() + minutos * 60
        while time.time() < limite:
            for msg in wa.ler_respostas():
                if f"#{codigo}" not in msg.texto.upper():
                    # não é do teste: devolve para a fila, o ciclo normal trata depois
                    db.desmarcar_whatsapp_lida(msg.id)
                    mostrar(f"(ignorei uma mensagem que não é do teste: {msg.texto[:60]!r})")
                    continue
                mostrar(f"📩 Recebi sua resposta: {msg.texto!r}")
                agente.comando_do_dono(msg.texto)
            esc = db.escalonamento(codigo)
            if esc and esc.status in ("respondido", "ignorado"):
                break
            time.sleep(intervalo_s)
    finally:
        agente.simulacao = simulacao_original

    esc = db.escalonamento(codigo)
    assert esc is not None
    resultado.status = esc.status
    resultado.resposta_dono = esc.resposta_dono
    resultado.resposta_cliente = esc.resposta_enviada
    resultado.aprendido = [i for i in db.listar_conhecimento(incluir_padrao=False) if i.id not in ids_antes]

    if esc.status not in ("respondido", "ignorado"):
        db.atualizar_escalonamento(codigo, status="ignorado")  # não deixa o teste em #pendentes
        mostrar("⏱ Não recebi a resposta a tempo. Confira se respondeu começando com o código "
                f"#{codigo}, no mesmo chat da mensagem do agente.")
        return resultado

    mostrar("\n===== Resultado =====")
    mostrar(f"Sua resposta:            {resultado.resposta_dono}")
    mostrar(f"Mensagem para o cliente: {resultado.resposta_cliente}")
    if resultado.aprendido:
        for item in resultado.aprendido:
            mostrar(f"Aprendido [K{item.id}]:    P: {item.pergunta}\n                         R: {item.resposta}")
        if not manter_aprendizado:
            for item in resultado.aprendido:
                db.remover_conhecimento(item.id)
            mostrar("(como era um teste, apaguei o que foi aprendido; use --manter-aprendizado para guardar)")
    else:
        mostrar("Aprendido: nada (a IA achou que a resposta vale só para este caso, ou a IA não estava disponível)")
    return resultado
