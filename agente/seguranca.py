"""Travas de segurança aplicadas a TODO texto antes de ser enviado ao cliente.

Os marketplaces punem quem tenta levar o cliente para fora da plataforma (telefone, WhatsApp,
links, e-mail, PIX direto). Se a resposta violar alguma regra, ela não é enviada e a conversa
vai para o dono decidir.
"""

from __future__ import annotations

import re

PADROES_PROIBIDOS = [
    (re.compile(r"(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[-\s.]?\d{4}"), "número de telefone"),
    (re.compile(r"\b\d{10,}\b"), "sequência longa de números (telefone/documento)"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "e-mail"),
    (re.compile(r"(https?://|www\.)\S+", re.I), "link"),
    (re.compile(r"\b[\w-]+\.(com|com\.br|net|org|shop|store|io|me|ly)\b", re.I), "endereço de site"),
    (re.compile(r"\b(whats\s?app|wpp|zap|zapzap|telegram|instagram|insta|facebook|direct)\b", re.I),
     "canal externo"),
    (re.compile(r"\b(chave\s+(do\s+)?pix|pix\s+direto|fa(z|ça|zer|ca)\s+(um\s+)?pix|(meu|nosso)\s+pix)\b", re.I),
     "pagamento por fora (PIX direto)"),
    (re.compile(r"\b(fora da (plataforma|shopee|shein|tiktok)|por fora|compra direta)\b", re.I),
     "negociação fora da plataforma"),
]


def verificar(texto: str, limite_caracteres: int) -> list[str]:
    """Devolve a lista de problemas encontrados (vazia = pode enviar)."""
    problemas: list[str] = []
    if not texto or not texto.strip():
        return ["resposta vazia"]
    if len(texto) > limite_caracteres:
        problemas.append(f"resposta com {len(texto)} caracteres (limite {limite_caracteres})")
    for padrao, descricao in PADROES_PROIBIDOS:
        if padrao.search(texto):
            problemas.append(f"contém {descricao}")
    return problemas


def limpar(texto: str) -> str:
    """Remove espaços sobrando e marcações que não aparecem bem nos chats dos marketplaces."""
    texto = texto.replace("**", "").replace("__", "")
    texto = re.sub(r"[ \t]+\n", "\n", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()
