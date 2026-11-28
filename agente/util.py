"""Funções utilitárias: normalização de texto, códigos, hashes, .env e pausas."""

from __future__ import annotations

import hashlib
import os
import random
import re
import secrets
import time
import unicodedata
from pathlib import Path

# Alfabeto sem caracteres ambíguos (0/O, 1/I/L) para os códigos enviados no WhatsApp.
ALFABETO_CODIGO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

STOPWORDS = {
    "a", "o", "e", "de", "da", "do", "das", "dos", "em", "no", "na", "nos", "nas",
    "um", "uma", "uns", "umas", "para", "pra", "pro", "por", "com", "sem", "que",
    "se", "eu", "voce", "vc", "vcs", "voces", "me", "te", "meu", "minha", "seu", "sua",
    "ele", "ela", "isso", "esse", "essa", "este", "esta", "ai", "la", "ja", "mais",
    "mas", "ou", "como", "qual", "quais", "quando", "onde", "tem", "ter", "ta", "esta",
    "estou", "sou", "ser", "foi", "vai", "vou", "ola", "oi", "bom", "boa", "dia",
    "tarde", "noite", "obrigado", "obrigada", "favor", "pf", "pfv", "por", "favor",
    "q", "eh", "e", "ne", "aqui", "sim", "nao", "so", "tb", "tambem", "muito",
}


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos, sem pontuação e com espaços simples."""
    texto = unicodedata.normalize("NFKD", texto or "")
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^a-zA-Z0-9\s]", " ", texto.lower())
    return re.sub(r"\s+", " ", texto).strip()


def palavras_chave(texto: str) -> set[str]:
    return {p for p in normalizar(texto).split() if len(p) > 1 and p not in STOPWORDS}


def similaridade(a: str, b: str) -> float:
    """Sobreposição simples de palavras-chave (0 a 1). Suficiente para ranquear o conhecimento."""
    pa, pb = palavras_chave(a), palavras_chave(b)
    if not pa or not pb:
        return 0.0
    comum = len(pa & pb)
    return comum / ((len(pa) * len(pb)) ** 0.5)


def hash_curto(*partes: str) -> str:
    h = hashlib.sha1("\x1f".join(partes).encode("utf-8")).hexdigest()
    return h[:16]


def gerar_codigo(tamanho: int = 4) -> str:
    return "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(tamanho))


def pausa(minimo: float = 0.6, maximo: float = 1.6) -> None:
    """Pausa aleatória curta entre ações no navegador, para não parecer um robô apressado."""
    time.sleep(random.uniform(minimo, maximo))


def carregar_env(caminho: str | Path = ".env") -> None:
    """Carrega variáveis de um arquivo .env simples (CHAVE=valor), sem sobrescrever as existentes."""
    caminho = Path(caminho)
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        chave, valor = chave.strip(), valor.strip().strip('"').strip("'")
        if chave and chave not in os.environ:
            os.environ[chave] = valor


def resumir(texto: str, limite: int = 300) -> str:
    texto = re.sub(r"\s+", " ", texto or "").strip()
    return texto if len(texto) <= limite else texto[: limite - 1] + "…"
