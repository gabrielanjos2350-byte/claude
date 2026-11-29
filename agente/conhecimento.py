"""Banco local (SQLite) com o que o agente sabe e o histórico do que ele fez.

Tabelas:
- conhecimento: mensagens padrão + respostas aprendidas com o dono.
- interacoes: cada mensagem de cliente tratada (evita responder duas vezes).
- escalonamentos: perguntas enviadas ao WhatsApp do dono aguardando resposta.
- whatsapp_lidas: mensagens do WhatsApp já processadas.
- estado: chave/valor (ex.: agente pausado).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .util import gerar_codigo, normalizar, similaridade

ESQUEMA = """
CREATE TABLE IF NOT EXISTS conhecimento (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chave TEXT UNIQUE,
    loja_id TEXT,
    plataforma TEXT,
    produto TEXT,
    pergunta TEXT NOT NULL,
    resposta TEXT NOT NULL,
    origem TEXT NOT NULL,
    usos INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS interacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loja_id TEXT NOT NULL,
    canal TEXT NOT NULL,
    conversa_chave TEXT NOT NULL,
    cliente TEXT,
    msg_hash TEXT NOT NULL,
    pergunta TEXT,
    acao TEXT NOT NULL,
    resposta TEXT,
    confianca REAL,
    motivo TEXT,
    status TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interacoes_hash ON interacoes(msg_hash);
CREATE TABLE IF NOT EXISTS escalonamentos (
    codigo TEXT PRIMARY KEY,
    loja_id TEXT NOT NULL,
    canal TEXT NOT NULL,
    conversa_chave TEXT NOT NULL,
    conversa_url TEXT,
    cliente TEXT,
    produto TEXT,
    pergunta TEXT NOT NULL,
    contexto TEXT,
    msg_hash TEXT,
    status TEXT NOT NULL DEFAULT 'pendente',
    resposta_dono TEXT,
    resposta_enviada TEXT,
    tentativas INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_lidas (
    msg_id TEXT PRIMARY KEY,
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS estado (
    chave TEXT PRIMARY KEY,
    valor TEXT
);
"""

STATUS_FINAIS = ("enviado", "escalado", "ignorado", "simulado")


def agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class ItemConhecimento:
    id: int
    chave: str | None
    loja_id: str | None
    plataforma: str | None
    produto: str | None
    pergunta: str
    resposta: str
    origem: str
    usos: int

    def rotulo(self) -> str:
        return self.chave or f"K{self.id}"


@dataclass
class Escalonamento:
    codigo: str
    loja_id: str
    canal: str
    conversa_chave: str
    conversa_url: str | None
    cliente: str | None
    produto: str | None
    pergunta: str
    contexto: str | None
    msg_hash: str | None
    status: str
    resposta_dono: str | None
    resposta_enviada: str | None
    tentativas: int
    criado_em: str


class BaseConhecimento:
    def __init__(self, caminho: str | Path):
        self.caminho = str(caminho)
        Path(self.caminho).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.caminho, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(ESQUEMA)
        self.db.commit()

    # ------------------------------------------------------------------ utilitários
    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.db.execute(sql, tuple(params))
            self.db.commit()
            return cur

    def _todos(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.db.execute(sql, tuple(params)))

    def fechar(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------ estado
    def obter_estado(self, chave: str, padrao: str | None = None) -> str | None:
        linhas = self._todos("SELECT valor FROM estado WHERE chave=?", (chave,))
        return linhas[0]["valor"] if linhas else padrao

    def definir_estado(self, chave: str, valor: str) -> None:
        self._exec("INSERT INTO estado(chave, valor) VALUES(?, ?) "
                   "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (chave, valor))

    # ------------------------------------------------------------------ conhecimento
    def sincronizar_padroes(self, mensagens: list[dict[str, Any]]) -> int:
        """Copia o mensagens_padrao.yaml para o banco (atualiza as que mudaram, desativa as removidas)."""
        ids = set()
        for m in mensagens:
            chave = f"padrao:{m['id']}"
            ids.add(chave)
            lojas = m.get("lojas") or []
            plataformas = m.get("plataformas") or []
            loja_id = ",".join(lojas) if lojas else None
            plataforma = ",".join(plataformas) if plataformas else None
            existente = self._todos("SELECT id FROM conhecimento WHERE chave=?", (chave,))
            if existente:
                self._exec(
                    "UPDATE conhecimento SET pergunta=?, resposta=?, loja_id=?, plataforma=?, ativo=1, "
                    "atualizado_em=? WHERE chave=?",
                    (m.get("quando", m["id"]), m["resposta"].strip(), loja_id, plataforma, agora(), chave),
                )
            else:
                self._exec(
                    "INSERT INTO conhecimento(chave, loja_id, plataforma, produto, pergunta, resposta, origem, "
                    "criado_em, atualizado_em) VALUES(?,?,?,?,?,?,?,?,?)",
                    (chave, loja_id, plataforma, None, m.get("quando", m["id"]), m["resposta"].strip(),
                     "padrao", agora(), agora()),
                )
        for linha in self._todos("SELECT chave FROM conhecimento WHERE origem='padrao' AND ativo=1"):
            if linha["chave"] not in ids:
                self._exec("UPDATE conhecimento SET ativo=0 WHERE chave=?", (linha["chave"],))
        return len(ids)

    def adicionar_conhecimento(self, pergunta: str, resposta: str, origem: str = "dono",
                               loja_id: str | None = None, plataforma: str | None = None,
                               produto: str | None = None) -> int:
        # Se já existe uma pergunta praticamente igual no mesmo escopo, atualiza a resposta.
        for item in self.listar_conhecimento(incluir_padrao=False):
            if (item.loja_id == loja_id and (item.produto or "") == (produto or "")
                    and normalizar(item.pergunta) == normalizar(pergunta)):
                self._exec("UPDATE conhecimento SET resposta=?, atualizado_em=? WHERE id=?",
                           (resposta, agora(), item.id))
                return item.id
        cur = self._exec(
            "INSERT INTO conhecimento(chave, loja_id, plataforma, produto, pergunta, resposta, origem, "
            "criado_em, atualizado_em) VALUES(NULL,?,?,?,?,?,?,?,?)",
            (loja_id, plataforma, produto, pergunta.strip(), resposta.strip(), origem, agora(), agora()),
        )
        return int(cur.lastrowid)

    def remover_conhecimento(self, item_id: int) -> bool:
        return self._exec("UPDATE conhecimento SET ativo=0 WHERE id=?", (item_id,)).rowcount > 0

    def registrar_uso(self, rotulos: Iterable[str]) -> None:
        for r in rotulos:
            if r.startswith("K") and r[1:].isdigit():
                self._exec("UPDATE conhecimento SET usos=usos+1 WHERE id=?", (int(r[1:]),))
            else:
                self._exec("UPDATE conhecimento SET usos=usos+1 WHERE chave=?", (r,))

    def listar_conhecimento(self, incluir_padrao: bool = True) -> list[ItemConhecimento]:
        sql = "SELECT * FROM conhecimento WHERE ativo=1"
        if not incluir_padrao:
            sql += " AND origem!='padrao'"
        sql += " ORDER BY id"
        return [ItemConhecimento(
            id=r["id"], chave=r["chave"], loja_id=r["loja_id"], plataforma=r["plataforma"],
            produto=r["produto"], pergunta=r["pergunta"], resposta=r["resposta"], origem=r["origem"],
            usos=r["usos"],
        ) for r in self._todos(sql)]

    @staticmethod
    def _vale_para(item: ItemConhecimento, loja_id: str, plataforma: str) -> bool:
        if item.loja_id and loja_id not in item.loja_id.split(","):
            return False
        if item.plataforma and plataforma not in item.plataforma.split(","):
            return False
        return True

    def padroes_para(self, loja_id: str, plataforma: str) -> list[ItemConhecimento]:
        return [i for i in self.listar_conhecimento() if i.origem == "padrao" and self._vale_para(i, loja_id, plataforma)]

    def relevantes(self, texto: str, loja_id: str, plataforma: str, produto: str = "",
                   limite: int = 25) -> list[ItemConhecimento]:
        """Conhecimento aprendido mais parecido com a mensagem do cliente (as padrão vão sempre)."""
        candidatos = []
        for item in self.listar_conhecimento(incluir_padrao=False):
            if not self._vale_para(item, loja_id, plataforma):
                continue
            nota = similaridade(texto, item.pergunta + " " + (item.produto or ""))
            if produto and item.produto and normalizar(item.produto) in normalizar(produto):
                nota += 0.3
            if item.loja_id:
                nota += 0.05
            candidatos.append((nota, item.usos, item))
        candidatos.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [c[2] for c in candidatos[:limite] if c[0] > 0] or [c[2] for c in candidatos[: min(5, limite)]]

    # ------------------------------------------------------------------ interações
    def ja_tratada(self, msg_hash: str) -> bool:
        marcadores = ",".join("?" * len(STATUS_FINAIS))
        return bool(self._todos(
            f"SELECT 1 FROM interacoes WHERE msg_hash=? AND status IN ({marcadores}) LIMIT 1",
            (msg_hash, *STATUS_FINAIS)))

    def registrar_interacao(self, loja_id: str, canal: str, conversa_chave: str, cliente: str | None,
                            msg_hash: str, pergunta: str, acao: str, resposta: str | None,
                            confianca: float | None, motivo: str | None, status: str) -> None:
        self._exec(
            "INSERT INTO interacoes(loja_id, canal, conversa_chave, cliente, msg_hash, pergunta, acao, resposta, "
            "confianca, motivo, status, criado_em) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (loja_id, canal, conversa_chave, cliente, msg_hash, pergunta, acao, resposta, confianca, motivo,
             status, agora()),
        )

    def clientes_para_revisitar(self, loja_id: str, canal: str, horas: int = 48) -> set[str]:
        """Conversas que deram erro recentemente: abrir de novo mesmo sem o aviso de "não lida"."""
        desde = (datetime.now() - timedelta(hours=horas)).isoformat(timespec="seconds")
        linhas = self._todos(
            "SELECT cliente, msg_hash FROM interacoes WHERE loja_id=? AND canal=? AND status='erro' AND criado_em>=?",
            (loja_id, canal, desde))
        return {r["cliente"] for r in linhas if r["cliente"] and not self.ja_tratada(r["msg_hash"])}

    def ultimas_interacoes(self, limite: int = 30) -> list[sqlite3.Row]:
        return self._todos("SELECT * FROM interacoes ORDER BY id DESC LIMIT ?", (limite,))

    def resumo_hoje(self) -> dict[str, int]:
        hoje = datetime.now().date().isoformat()
        linhas = self._todos("SELECT status, COUNT(*) n FROM interacoes WHERE criado_em >= ? GROUP BY status",
                             (hoje,))
        return {r["status"]: r["n"] for r in linhas}

    # ------------------------------------------------------------------ escalonamentos
    def criar_escalonamento(self, loja_id: str, canal: str, conversa_chave: str, conversa_url: str | None,
                            cliente: str | None, produto: str | None, pergunta: str, contexto: str,
                            msg_hash: str) -> str:
        while True:
            codigo = gerar_codigo()
            if not self._todos("SELECT 1 FROM escalonamentos WHERE codigo=?", (codigo,)):
                break
        self._exec(
            "INSERT INTO escalonamentos(codigo, loja_id, canal, conversa_chave, conversa_url, cliente, produto, "
            "pergunta, contexto, msg_hash, criado_em, atualizado_em) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (codigo, loja_id, canal, conversa_chave, conversa_url, cliente, produto, pergunta, contexto,
             msg_hash, agora(), agora()),
        )
        return codigo

    @staticmethod
    def _esc(r: sqlite3.Row) -> Escalonamento:
        return Escalonamento(
            codigo=r["codigo"], loja_id=r["loja_id"], canal=r["canal"], conversa_chave=r["conversa_chave"],
            conversa_url=r["conversa_url"], cliente=r["cliente"], produto=r["produto"], pergunta=r["pergunta"],
            contexto=r["contexto"], msg_hash=r["msg_hash"], status=r["status"], resposta_dono=r["resposta_dono"],
            resposta_enviada=r["resposta_enviada"], tentativas=r["tentativas"], criado_em=r["criado_em"],
        )

    def escalonamento(self, codigo: str) -> Escalonamento | None:
        linhas = self._todos("SELECT * FROM escalonamentos WHERE codigo=?", (codigo.upper(),))
        return self._esc(linhas[0]) if linhas else None

    def escalonamentos(self, status: str | None = "pendente") -> list[Escalonamento]:
        if status:
            linhas = self._todos("SELECT * FROM escalonamentos WHERE status=? ORDER BY criado_em", (status,))
        else:
            linhas = self._todos("SELECT * FROM escalonamentos ORDER BY criado_em DESC LIMIT 50")
        return [self._esc(r) for r in linhas]

    def escalonamento_aberto_da_conversa(self, loja_id: str, canal: str, conversa_chave: str) -> Escalonamento | None:
        linhas = self._todos(
            "SELECT * FROM escalonamentos WHERE loja_id=? AND canal=? AND conversa_chave=? "
            "AND status IN ('pendente','aguardando_envio') ORDER BY criado_em DESC LIMIT 1",
            (loja_id, canal, conversa_chave))
        return self._esc(linhas[0]) if linhas else None

    def atualizar_escalonamento(self, codigo: str, **campos: Any) -> None:
        if not campos:
            return
        campos["atualizado_em"] = agora()
        sets = ", ".join(f"{k}=?" for k in campos)
        self._exec(f"UPDATE escalonamentos SET {sets} WHERE codigo=?", (*campos.values(), codigo.upper()))

    # ------------------------------------------------------------------ whatsapp
    def whatsapp_ja_lida(self, msg_id: str) -> bool:
        return bool(self._todos("SELECT 1 FROM whatsapp_lidas WHERE msg_id=?", (msg_id,)))

    def desmarcar_whatsapp_lida(self, msg_id: str) -> None:
        self._exec("DELETE FROM whatsapp_lidas WHERE msg_id=?", (msg_id,))

    def marcar_whatsapp_lida(self, msg_id: str) -> None:
        self._exec("INSERT OR IGNORE INTO whatsapp_lidas(msg_id, criado_em) VALUES(?, ?)", (msg_id, agora()))

    def exportar(self) -> str:
        dados = [i.__dict__ for i in self.listar_conhecimento()]
        return json.dumps(dados, ensure_ascii=False, indent=2)
