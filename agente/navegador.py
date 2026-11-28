"""Abre o Google Chrome com as contas logadas.

Dois modos:
- "perfil" (recomendado): o agente abre o Chrome usando uma pasta de perfil própria
  (perfis/<nome>). Você faz login uma única vez (comando `login`) e as sessões ficam salvas.
  Para ter duas contas da MESMA plataforma, use perfis diferentes.
- "cdp": conecta num Chrome que você já deixou aberto com --remote-debugging-port=9222.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

log = logging.getLogger(__name__)

ARGS_CHROME = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate",
]


class Navegador:
    def __init__(self, cfg_navegador: dict[str, Any]):
        self.cfg = cfg_navegador
        self._pw: Playwright | None = None
        self._contextos: dict[str, BrowserContext] = {}
        self._browser_cdp = None
        self._paginas_abertas: list[Page] = []

    def __enter__(self) -> "Navegador":
        self._pw = sync_playwright().start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.fechar()

    def fechar(self) -> None:
        for pagina in self._paginas_abertas:
            try:
                if not pagina.is_closed():
                    pagina.close()
            except Exception:
                pass
        self._paginas_abertas.clear()
        if self.cfg.get("modo") == "perfil":
            for ctx in self._contextos.values():
                try:
                    ctx.close()
                except Exception:
                    pass
        self._contextos.clear()
        self._browser_cdp = None  # no modo CDP o Chrome é seu: não fechamos
        if self._pw:
            self._pw.stop()
            self._pw = None

    def contexto(self, perfil: str) -> BrowserContext:
        if perfil in self._contextos:
            return self._contextos[perfil]
        assert self._pw is not None, "use 'with Navegador(...) as nav:'"
        if self.cfg.get("modo") == "cdp":
            if self._browser_cdp is None:
                log.info("Conectando no Chrome aberto em %s", self.cfg["cdp_url"])
                self._browser_cdp = self._pw.chromium.connect_over_cdp(self.cfg["cdp_url"])
            ctx = self._browser_cdp.contexts[0] if self._browser_cdp.contexts else self._browser_cdp.new_context()
        else:
            pasta = Path(self.cfg["pasta_perfis"]) / perfil
            pasta.mkdir(parents=True, exist_ok=True)
            opcoes: dict[str, Any] = dict(
                user_data_dir=str(pasta),
                headless=bool(self.cfg.get("invisivel", False)),
                args=ARGS_CHROME,
                viewport=None if not self.cfg.get("invisivel") else {"width": 1440, "height": 900},
                locale="pt-BR",
                ignore_default_args=["--enable-automation"],
            )
            if self.cfg.get("executavel"):
                opcoes["executable_path"] = self.cfg["executavel"]
            elif self.cfg.get("canal"):
                opcoes["channel"] = self.cfg["canal"]
            log.info("Abrindo Chrome com o perfil '%s' (%s)", perfil, pasta)
            try:
                ctx = self._pw.chromium.launch_persistent_context(**opcoes)
            except Exception as e:
                msg = str(e)
                if "ProcessSingleton" in msg or "already in use" in msg or "SingletonLock" in msg:
                    raise RuntimeError(
                        f"O perfil '{perfil}' já está aberto em outra janela do Chrome. "
                        "Feche essa janela e tente de novo.") from e
                raise
            # A janela inicial vazia do perfil fica para o usuário; usamos abas novas.
        ctx.set_default_timeout(30_000)
        self._contextos[perfil] = ctx
        return ctx

    def nova_pagina(self, perfil: str) -> Page:
        ctx = self.contexto(perfil)
        pagina = ctx.new_page()
        self._paginas_abertas.append(pagina)
        return pagina

    def fechar_pagina(self, pagina: Page) -> None:
        try:
            if pagina in self._paginas_abertas:
                self._paginas_abertas.remove(pagina)
            if not pagina.is_closed():
                pagina.close()
        except Exception:
            pass
