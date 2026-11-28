"""Leitura e envio de mensagens nas páginas dos marketplaces.

Em vez de um código fixo por site (que quebra a cada mudança de layout), há dois "modelos" de
página, guiados por seletores salvos em YAML:

- layout "chat":      lista de conversas -> abre a conversa -> lê as bolhas -> digita e envia.
                      (Shopee, TikTok Shop, Shein, mensagens pós-venda do Mercado Livre)
- layout "perguntas": lista de perguntas, cada uma com seu campo de resposta.
                      (perguntas pré-venda do Mercado Livre)

Os seletores de cada site são descobertos pelo comando `calibrar` (com ajuda da IA) e podem
ser ajustados à mão em dados/seletores/.
"""

from __future__ import annotations

import logging
import time
from typing import Iterator

from playwright.sync_api import Frame, Locator, Page

from .config import Canal, Loja
from .modelos import Conversa, Mensagem
from .util import normalizar, pausa, resumir

log = logging.getLogger(__name__)

MAX_MENSAGENS_HISTORICO = 20
PALAVRAS_LOGIN = ("login", "signin", "sign-in", "entrar", "/sso", "authorize", "account/verify")


class ErroPlataforma(Exception):
    pass


class SeletoresNaoCalibrados(ErroPlataforma):
    pass


class SeletorQuebrado(ErroPlataforma):
    pass


class NaoLogado(ErroPlataforma):
    pass


# Lê as bolhas de mensagem em uma única chamada ao navegador e descobre quem escreveu cada uma:
# 1) pelos seletores de cliente/loja (marcados antes com data-agente-*), ou
# 2) pela posição na tela: bolhas à esquerda = cliente, à direita = loja.
JS_LER_MENSAGENS = """
(els, args) => {
  const [selTexto, porPosicao] = args;
  const marcado = (el, attr) => el.hasAttribute(attr) || !!el.closest('[' + attr + ']') || !!el.querySelector('[' + attr + ']');
  const caixa = (el) => {
    const r = document.createRange();
    r.selectNodeContents(el);
    const b = r.getBoundingClientRect();
    return (b.width > 0 && b.height > 0) ? b : el.getBoundingClientRect();
  };
  let container = null;
  if (els.length) {
    container = els[0].parentElement;
    const ultimo = els[els.length - 1];
    const larguraBolha = els[0].getBoundingClientRect().width;
    while (container && container !== document.body &&
           (!container.contains(ultimo) || container.getBoundingClientRect().width < larguraBolha * 1.4)) {
      container = container.parentElement;
    }
  }
  const ref = container ? container.getBoundingClientRect() : {left: 0, right: window.innerWidth};
  const meio = (ref.left + ref.right) / 2;
  return els.map((el) => {
    let texto = '';
    if (selTexto) {
      try {
        texto = [...el.querySelectorAll(selTexto)].map(n => (n.innerText || '').trim()).filter(Boolean).join('\\n');
      } catch (e) {}
    }
    if (!texto) texto = (el.innerText || '').trim();
    let autor = null;
    if (marcado(el, 'data-agente-cliente')) autor = 'cliente';
    else if (marcado(el, 'data-agente-loja')) autor = 'loja';
    else if (porPosicao) {
      const b = caixa(el);
      if (b.width > 0) autor = ((b.left + b.right) / 2) < meio ? 'cliente' : 'loja';
    }
    const temMidia = !!el.querySelector('img, video, audio, canvas');
    return {texto, autor, temMidia};
  });
}
"""

JS_LIMPAR_MARCAS = """() => document.querySelectorAll('[data-agente-cliente],[data-agente-loja]').forEach(e => {
  e.removeAttribute('data-agente-cliente'); e.removeAttribute('data-agente-loja'); })"""


def _texto(loc: Locator) -> str:
    """inner_text sem travar quando o elemento não existe."""
    try:
        if loc.count() == 0:
            return ""
        return (loc.first.inner_text(timeout=5000) or "").strip()
    except Exception:
        return ""


def _primeira_linha(texto: str) -> str:
    for linha in (texto or "").splitlines():
        if linha.strip():
            return linha.strip()
    return ""


class AdaptadorBase:
    def __init__(self, loja: Loja, canal: Canal, pagina: Page):
        self.loja = loja
        self.canal = canal
        self.pagina = pagina
        self.sel = canal.seletores
        if not canal.calibrado():
            raise SeletoresNaoCalibrados(
                f"{loja.nome} / {canal.nome}: seletores ainda não calibrados. "
                f"Rode: python -m agente calibrar --loja {loja.id} --canal {canal.nome}")

    # ------------------------------------------------------------------ navegação
    def abrir(self, url: str | None = None) -> None:
        destino = url or self.canal.url
        if not destino:
            raise ErroPlataforma(f"{self.loja.nome} / {self.canal.nome}: canal sem URL. Rode o calibrar.")
        log.debug("Abrindo %s", destino)
        self.pagina.goto(destino, wait_until="domcontentloaded", timeout=60_000)
        self.pagina.wait_for_timeout(self.canal.espera_carregar_ms)
        atual = self.pagina.url.lower()
        if any(p in atual for p in PALAVRAS_LOGIN) and not any(p in destino.lower() for p in PALAVRAS_LOGIN):
            raise NaoLogado(f"{self.loja.nome}: a página pediu login ({self.pagina.url}). "
                            f"Rode: python -m agente login --perfil {self.loja.perfil}")

    def frame_com(self, seletor: str, espera_s: float = 15) -> Frame:
        """O chat de alguns sites fica dentro de um iframe: procura em todos os frames."""
        limite = time.time() + espera_s
        while True:
            for frame in [self.pagina.main_frame, *self.pagina.frames]:
                try:
                    if frame.locator(seletor).count() > 0:
                        return frame
                except Exception:
                    continue
            if time.time() > limite:
                return self.pagina.main_frame
            self.pagina.wait_for_timeout(700)

    def listar_pendentes(self, revisitar: set[str] | None = None) -> Iterator[Conversa]:
        raise NotImplementedError

    def responder(self, conversa: Conversa, texto: str) -> bool:
        raise NotImplementedError

    def reabrir(self, conversa_chave: str, conversa_url: str | None, cliente: str | None) -> Conversa | None:
        raise NotImplementedError


class AdaptadorChat(AdaptadorBase):
    def _ler_mensagens(self, frame: Frame) -> list[Mensagem]:
        frame.evaluate(JS_LIMPAR_MARCAS)
        for campo, atributo in (("mensagem_cliente", "data-agente-cliente"), ("mensagem_loja", "data-agente-loja")):
            if self.sel.get(campo):
                try:
                    frame.locator(self.sel[campo]).evaluate_all(
                        f"els => els.forEach(e => e.setAttribute('{atributo}', '1'))")
                except Exception as e:
                    log.debug("Seletor %s falhou: %s", campo, e)
        brutas = frame.locator(self.sel["mensagem"]).evaluate_all(
            JS_LER_MENSAGENS, [self.sel.get("texto_mensagem") or "", self.canal.autor_por_posicao])
        mensagens = []
        for b in brutas[-MAX_MENSAGENS_HISTORICO:]:
            texto = (b.get("texto") or "").strip()
            if not texto and b.get("temMidia"):
                texto = "[cliente enviou imagem/arquivo]" if b.get("autor") == "cliente" else "[imagem/arquivo]"
            if not texto or not b.get("autor"):
                continue
            mensagens.append(Mensagem(autor=b["autor"], texto=texto))
        return mensagens

    @staticmethod
    def _pendentes(mensagens: list[Mensagem]) -> list[Mensagem]:
        pend: list[Mensagem] = []
        for m in reversed(mensagens):
            if m.autor != "cliente":
                break
            pend.append(m)
        return list(reversed(pend))

    def _conversa_aberta(self, frame: Frame, texto_item: str) -> Conversa:
        self.frame_com(self.sel["mensagem"], espera_s=8)
        mensagens = self._ler_mensagens(frame)
        cliente = _texto(frame.locator(self.sel["nome_cliente"])) if self.sel.get("nome_cliente") else ""
        cliente = _primeira_linha(cliente) or _primeira_linha(texto_item) or "cliente"
        produto = resumir(_texto(frame.locator(self.sel["produto"])), 200) if self.sel.get("produto") else ""
        url = self.pagina.url
        chave = normalizar(cliente)
        if url.split("?")[0].rstrip("/") != self.canal.url.split("?")[0].rstrip("/"):
            chave += "|" + url.split("#")[0]
        return Conversa(
            loja_id=self.loja.id, canal=self.canal.nome, layout="chat", chave=chave, cliente=cliente,
            produto=produto, url=url, mensagens=mensagens, pendentes=self._pendentes(mensagens),
            extra={"frame": frame},
        )

    def listar_pendentes(self, revisitar: set[str] | None = None) -> Iterator[Conversa]:
        self.abrir()
        frame = self.frame_com(self.sel["item_conversa"])
        itens = frame.locator(self.sel["item_conversa"])
        total = itens.count()
        if total == 0:
            raise SeletorQuebrado(
                f"{self.loja.nome} / {self.canal.nome}: nenhuma conversa encontrada com o seletor "
                f"'{self.sel['item_conversa']}'. O site pode ter mudado: rode o calibrar de novo.")
        revisitar_norm = {normalizar(r) for r in (revisitar or set())}

        # Primeiro anota quais conversas abrir (pelo nome), porque a lista muda de ordem quando respondemos.
        alvos: list[tuple[int, str]] = []
        for i in range(min(total, self.canal.max_itens)):
            item = itens.nth(i)
            try:
                texto_item = item.inner_text(timeout=5000)
            except Exception:
                continue
            nome = _primeira_linha(texto_item)
            tem_badge = bool(self.sel.get("nao_lida")) and item.locator(self.sel["nao_lida"]).count() > 0
            if self.canal.somente_nao_lidas and self.sel.get("nao_lida"):
                if not tem_badge and normalizar(nome) not in revisitar_norm:
                    continue
            alvos.append((i, texto_item))
        log.info("%s / %s: %d conversas na lista, %d para verificar", self.loja.nome, self.canal.nome, total, len(alvos))

        for indice, texto_item in alvos:
            nome = _primeira_linha(texto_item)
            candidatos = frame.locator(self.sel["item_conversa"]).filter(has_text=nome) if nome else None
            item = candidatos.first if candidatos is not None and candidatos.count() else \
                frame.locator(self.sel["item_conversa"]).nth(indice)
            try:
                item.scroll_into_view_if_needed(timeout=5000)
                item.click(timeout=10_000)
            except Exception as e:
                log.warning("Não consegui abrir a conversa '%s': %s", nome, e)
                continue
            pausa(1.2, 2.2)
            conversa = self._conversa_aberta(frame, texto_item)
            if conversa.pendentes:
                yield conversa

    def responder(self, conversa: Conversa, texto: str) -> bool:
        frame: Frame = conversa.extra.get("frame") or self.frame_com(self.sel["campo_mensagem"])
        campo = frame.locator(self.sel["campo_mensagem"]).last
        campo.wait_for(state="visible", timeout=15_000)
        campo.click()
        pausa(0.3, 0.8)
        tag = campo.evaluate("e => e.tagName.toLowerCase()")
        if tag in ("textarea", "input"):
            campo.fill(texto)
        else:  # campo contenteditable
            for i, linha in enumerate(texto.split("\n")):
                if i:
                    self.pagina.keyboard.press("Shift+Enter")
                if linha:
                    self.pagina.keyboard.insert_text(linha)
        pausa(0.5, 1.2)
        botao = frame.locator(self.sel["botao_enviar"]) if self.sel.get("botao_enviar") else None
        if botao is not None and botao.count() > 0:
            botao.last.click()
        else:
            campo.press("Enter")
        self.pagina.wait_for_timeout(2500)
        trecho = normalizar(texto)[:40]
        for m in reversed(self._ler_mensagens(frame)[-4:]):
            if m.autor == "loja" and trecho and trecho[:25] in normalizar(m.texto):
                return True
        log.warning("Enviei para %s, mas não consegui confirmar a mensagem na tela.", conversa.cliente)
        return False

    def reabrir(self, conversa_chave: str, conversa_url: str | None, cliente: str | None) -> Conversa | None:
        if conversa_url and "|" in conversa_chave:
            self.abrir(conversa_url)
            frame = self.frame_com(self.sel["mensagem"])
            return self._conversa_aberta(frame, cliente or "")
        self.abrir()
        frame = self.frame_com(self.sel["item_conversa"])
        itens = frame.locator(self.sel["item_conversa"]).filter(has_text=cliente or "")
        if not cliente or itens.count() == 0:
            return None
        itens.first.click()
        pausa(1.2, 2.0)
        return self._conversa_aberta(frame, cliente)


class AdaptadorPerguntas(AdaptadorBase):
    def _localizar_item(self, frame: Frame, pergunta: str) -> Locator | None:
        trecho = _primeira_linha(pergunta)[:60]
        itens = frame.locator(self.sel["item_pergunta"]).filter(has_text=trecho)
        return itens.first if trecho and itens.count() else None

    def _montar(self, frame: Frame, item: Locator) -> Conversa | None:
        pergunta = _texto(item.locator(self.sel["texto_pergunta"]))
        if not pergunta:
            return None
        produto = resumir(_texto(item.locator(self.sel["produto"])), 200) if self.sel.get("produto") else ""
        cliente = _texto(item.locator(self.sel["nome_cliente"])) if self.sel.get("nome_cliente") else ""
        chave = "pergunta|" + normalizar(produto)[:40] + "|" + normalizar(pergunta)[:80]
        msg = Mensagem(autor="cliente", texto=pergunta)
        return Conversa(
            loja_id=self.loja.id, canal=self.canal.nome, layout="perguntas", chave=chave,
            cliente=_primeira_linha(cliente), produto=produto, url=self.pagina.url, mensagens=[msg],
            pendentes=[msg], extra={"frame": frame, "pergunta": pergunta},
        )

    def listar_pendentes(self, revisitar: set[str] | None = None) -> Iterator[Conversa]:
        self.abrir()
        frame = self.frame_com(self.sel["item_pergunta"], espera_s=10)
        vistas: set[str] = set()
        for _ in range(self.canal.max_itens):
            itens = frame.locator(self.sel["item_pergunta"])
            proxima = None
            for i in range(min(itens.count(), self.canal.max_itens)):
                conversa = self._montar(frame, itens.nth(i))
                if conversa and conversa.chave not in vistas:
                    proxima = conversa
                    break
            if proxima is None:
                return
            vistas.add(proxima.chave)
            yield proxima

    def responder(self, conversa: Conversa, texto: str) -> bool:
        frame: Frame = conversa.extra["frame"]
        item = self._localizar_item(frame, conversa.extra["pergunta"])
        if item is None:
            raise ErroPlataforma("a pergunta não está mais na tela (já respondida ou removida?)")
        if self.sel.get("botao_abrir_resposta"):
            abrir = item.locator(self.sel["botao_abrir_resposta"])
            if abrir.count():
                abrir.first.click()
                pausa(0.6, 1.2)
        campo = item.locator(self.sel["campo_resposta"])
        if campo.count() == 0:  # alguns sites abrem o campo fora do card (modal)
            campo = frame.locator(self.sel["campo_resposta"])
        campo = campo.first
        campo.wait_for(state="visible", timeout=15_000)
        campo.click()
        if campo.evaluate("e => e.tagName.toLowerCase()") in ("textarea", "input"):
            campo.fill(texto)
        else:
            self.pagina.keyboard.insert_text(texto)
        pausa(0.6, 1.2)
        botao = item.locator(self.sel["botao_enviar"]) if self.sel.get("botao_enviar") else None
        if botao is None or botao.count() == 0:
            botao = frame.locator(self.sel["botao_enviar"]) if self.sel.get("botao_enviar") else None
        if botao is not None and botao.count() > 0:
            botao.first.click()
        else:
            campo.press("Enter")
        self.pagina.wait_for_timeout(3000)
        return self._localizar_item(frame, conversa.extra["pergunta"]) is None or \
            normalizar(texto)[:25] in normalizar(_texto(frame.locator(self.sel["item_pergunta"])))

    def reabrir(self, conversa_chave: str, conversa_url: str | None, cliente: str | None) -> Conversa | None:
        self.abrir()
        frame = self.frame_com(self.sel["item_pergunta"], espera_s=10)
        alvo = conversa_chave.split("|")[-1]
        itens = frame.locator(self.sel["item_pergunta"])
        for i in range(min(itens.count(), 100)):
            conversa = self._montar(frame, itens.nth(i))
            if conversa and conversa.chave.split("|")[-1] == alvo:
                return conversa
        return None


def criar_adaptador(loja: Loja, canal: Canal, pagina: Page) -> AdaptadorBase:
    if canal.layout == "perguntas":
        return AdaptadorPerguntas(loja, canal, pagina)
    return AdaptadorChat(loja, canal, pagina)
