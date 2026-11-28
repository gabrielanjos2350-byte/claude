"""Comunicação com o dono da loja pelo WhatsApp.

Método "web" (padrão): usa o WhatsApp Web aberto no Chrome do agente. Envia as perguntas para o
número do dono e lê as respostas dele no mesmo chat. Funciona inclusive mandando para o seu
próprio número ("conversa com você mesmo").

Método "cloud_api": usa a API oficial do WhatsApp Business (Meta) apenas para ENVIAR os avisos.
As respostas, nesse caso, são dadas pelo comando `python -m agente responder CODIGO "texto"`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from dataclasses import dataclass
from typing import Any

import yaml
from playwright.sync_api import Page

from .config import PASTA_SELETORES_PADRAO
from .conhecimento import BaseConhecimento
from .util import hash_curto, pausa

log = logging.getLogger(__name__)

MARCADOR = "🤖"  # toda mensagem do agente começa com isso; assim ele não lê as próprias mensagens
CABECALHO = f"{MARCADOR} *Agente de Atendimento*"


@dataclass
class MensagemDono:
    id: str
    texto: str  # texto escrito pelo dono (sem a citação)
    completo: str = ""  # texto da bolha inteira, incluindo a mensagem citada


def eh_do_agente(texto: str) -> bool:
    return texto.startswith(MARCADOR) or "Agente de Atendimento" in texto[:80]


class WhatsAppBase:
    def enviar(self, texto: str) -> None:
        raise NotImplementedError

    def ler_respostas(self) -> list[MensagemDono]:
        return []

    def fechar(self) -> None:
        pass


class WhatsAppDesativado(WhatsAppBase):
    def enviar(self, texto: str) -> None:
        log.info("[WhatsApp desativado] %s", texto.replace("\n", " | "))


class WhatsAppWeb(WhatsAppBase):
    URL = "https://web.whatsapp.com/send?phone={numero}"

    def __init__(self, pagina: Page, numero: str, db: BaseConhecimento, seletores: dict[str, str] | None = None):
        self.pagina = pagina
        self.numero = numero
        self.db = db
        padrao = yaml.safe_load((PASTA_SELETORES_PADRAO / "whatsapp.yaml").read_text(encoding="utf-8"))
        self.sel = {**padrao.get("seletores", {}), **(seletores or {})}
        self._aberto = False

    def _abrir_chat(self) -> None:
        if self._aberto:
            return
        log.info("Abrindo WhatsApp Web (chat do dono %s)", self.numero)
        self.pagina.goto(self.URL.format(numero=self.numero), wait_until="domcontentloaded", timeout=90_000)
        campo = self.pagina.locator(self.sel["campo"])
        qr = self.pagina.locator(self.sel["qr_code"])
        for _ in range(120):  # até ~2 minutos (o WhatsApp Web demora para sincronizar)
            if campo.count() > 0:
                break
            if qr.count() > 0:
                raise RuntimeError("WhatsApp Web não está conectado neste perfil. Rode: python -m agente login "
                                   "e leia o QR code com o celular.")
            if self.pagina.locator(self.sel["numero_invalido"]).count() > 0:
                raise RuntimeError(f"O WhatsApp diz que o número {self.numero} é inválido. Confira o numero_dono.")
            self.pagina.wait_for_timeout(1000)
        else:
            raise RuntimeError("O WhatsApp Web não abriu a conversa a tempo.")
        self.pagina.wait_for_timeout(2500)
        self._aberto = True

    def enviar(self, texto: str) -> None:
        self._abrir_chat()
        campo = self.pagina.locator(self.sel["campo"]).last
        campo.click()
        for i, linha in enumerate(texto.split("\n")):
            if i:
                self.pagina.keyboard.press("Shift+Enter")
            if linha:
                self.pagina.keyboard.insert_text(linha)
        pausa(0.4, 0.9)
        self.pagina.keyboard.press("Enter")
        self.pagina.wait_for_timeout(1500)

    def _mensagens_na_tela(self) -> list[MensagemDono]:
        # O WhatsApp Web desenha emojis como <img alt="🤖">: por isso o texto é montado trocando
        # cada imagem pelo seu "alt" (senão o agente não reconheceria as próprias mensagens).
        brutas = self.pagina.locator(self.sel["mensagem"]).evaluate_all(
            """(els, args) => {
                const [selTexto, selMeta] = args;
                const txt = (n) => {
                    const c = n.cloneNode(true);
                    c.querySelectorAll('img[alt]').forEach(i => i.replaceWith(document.createTextNode(i.alt)));
                    c.querySelectorAll('br').forEach(b => b.replaceWith(document.createTextNode('\\n')));
                    return (c.textContent || '').trim();
                };
                return els.map(el => {
                    const idEl = el.closest('[data-id]');
                    const meta = el.querySelector(selMeta);
                    const partes = [...el.querySelectorAll(selTexto)].map(txt).filter(Boolean);
                    return {
                        id: idEl ? idEl.getAttribute('data-id') : '',
                        meta: meta ? meta.getAttribute('data-pre-plain-text') : '',
                        partes: partes,
                        completo: txt(el),
                    };
                });
            }""",
            [self.sel["texto"], self.sel["meta"]],
        )
        mensagens = []
        for b in brutas:
            partes = b.get("partes") or []
            # Quando o dono usa "responder" (citação), o texto citado vem primeiro e o dele por último.
            principal = (partes[-1] if partes else b.get("completo", "")) or ""
            completo = "\n".join(partes) if partes else b.get("completo", "")
            msg_id = b.get("id") or hash_curto(b.get("meta") or "", completo)
            mensagens.append(MensagemDono(id=msg_id, texto=principal.strip(), completo=completo))
        return mensagens

    def ler_respostas(self) -> list[MensagemDono]:
        self._abrir_chat()
        mensagens = self._mensagens_na_tela()
        primeira_vez = self.db.obter_estado("whatsapp_inicializado") != "1"
        novas = []
        for m in mensagens:
            if self.db.whatsapp_ja_lida(m.id):
                continue
            self.db.marcar_whatsapp_lida(m.id)
            if primeira_vez or not m.texto or eh_do_agente(m.texto):
                continue  # na primeira execução, só registra o histórico antigo sem agir
            if "#" not in m.completo:
                continue
            novas.append(MensagemDono(id=m.id, texto=_juntar_codigo_citado(m.texto, m.completo), completo=m.completo))
        if primeira_vez:
            self.db.definir_estado("whatsapp_inicializado", "1")
        return novas


def _juntar_codigo_citado(principal: str, completo: str) -> str:
    """Se o dono respondeu citando a mensagem do agente e não digitou o código, usa o código da citação."""
    if re.search(r"#[A-Za-z0-9]{4}\b", principal) or principal.strip().startswith("#"):
        return principal
    citado = re.search(r"#([A-Z0-9]{4})\b", completo)
    return f"#{citado.group(1)} {principal}" if citado else principal


class WhatsAppCloudAPI(WhatsAppBase):
    def __init__(self, numero: str, cfg: dict[str, Any]):
        self.numero = numero
        self.phone_number_id = cfg.get("phone_number_id", "")
        self.versao = cfg.get("versao", "v21.0")
        self.token = os.environ.get(cfg.get("token_env", "WHATSAPP_TOKEN"), "")
        if not self.token or not self.phone_number_id:
            raise RuntimeError("Para cloud_api defina whatsapp.cloud_api.phone_number_id e a variável WHATSAPP_TOKEN")

    def enviar(self, texto: str) -> None:
        corpo = json.dumps({
            "messaging_product": "whatsapp", "to": self.numero, "type": "text",
            "text": {"body": texto, "preview_url": False},
        }).encode()
        req = urllib.request.Request(
            f"https://graph.facebook.com/{self.versao}/{self.phone_number_id}/messages", data=corpo,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"WhatsApp Cloud API respondeu {resp.status}")


# ---------------------------------------------------------------------- textos enviados ao dono
def texto_escalonamento(codigo: str, loja_nome: str, plataforma: str, canal: str, cliente: str, produto: str,
                        mensagens_cliente: str, resumo: str, motivo: str) -> str:
    linhas = [
        CABECALHO,
        f"❓ Preciso da sua ajuda — código *#{codigo}*",
        f"🏪 {loja_nome} ({plataforma} · {canal})",
    ]
    if cliente:
        linhas.append(f"👤 Cliente: {cliente}")
    if produto:
        linhas.append(f"📦 {produto}")
    linhas += [
        f"💬 Cliente: \"{mensagens_cliente[:700]}\"",
        f"📝 Resumo: {resumo}",
        f"🧠 Por que não respondi: {motivo}",
        "",
        f"Responda começando com *#{codigo}* e a resposta. Ex.: #{codigo} Temos sim, envio em 24h.",
        f"Para não responder: #ignorar {codigo}",
    ]
    return "\n".join(linhas)


def texto_simples(mensagem: str) -> str:
    return f"{CABECALHO}\n{mensagem}"


AJUDA = """Comandos que você pode mandar aqui:
• #CODIGO resposta → respondo o cliente e aprendo
• #ignorar CODIGO → descarto a pergunta
• #aprender pergunta = resposta → ensino algo novo
• #pendentes → lista o que está aguardando você
• #pausar / #retomar → pausa ou volta a responder
• #status → resumo de hoje"""
