"""Estruturas de dados compartilhadas entre os módulos."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .util import hash_curto


@dataclass
class Mensagem:
    autor: str  # "cliente" ou "loja"
    texto: str


@dataclass
class Conversa:
    loja_id: str
    canal: str
    layout: str
    chave: str
    cliente: str
    produto: str
    url: str
    mensagens: list[Mensagem]  # histórico recente (mais antigas primeiro)
    pendentes: list[Mensagem]  # mensagens do cliente depois da última resposta da loja
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def texto_pendente(self) -> str:
        return "\n".join(m.texto for m in self.pendentes)

    @property
    def msg_hash(self) -> str:
        return hash_curto(self.loja_id, self.canal, self.chave, self.texto_pendente)


@dataclass
class Decisao:
    acao: str  # "responder", "escalar" ou "ignorar"
    resposta: str
    confianca: float
    motivo: str
    resumo_pergunta: str
    conhecimento_usado: list[str]


@dataclass
class RespostaDono:
    resposta_cliente: str
    aprender: bool
    pergunta_generalizada: str
    resposta_generalizada: str
    especifico_do_produto: bool
    vale_para_todas_lojas: bool
