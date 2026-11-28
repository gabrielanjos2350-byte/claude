from __future__ import annotations

import glob
import shutil
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def caminho_chromium() -> str | None:
    """Chromium para os testes: o do Playwright instalado na máquina (ou None = Chrome do sistema)."""
    achados = sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"))
    return achados[-1] if achados else None


def url_fixture(nome: str, query: str = "") -> str:
    return (FIXTURES / nome).as_uri() + (f"?{query}" if query else "")


SELETORES_CHAT = {
    "item_conversa": ".conv",
    "nao_lida": ".badge",
    "nome_cliente": "#cabecalho",
    "produto": "#produto",
    "mensagem": ".bolha",
    "mensagem_cliente": ".msg-in",
    "mensagem_loja": "",
    "texto_mensagem": ".txt",
    "campo_mensagem": "#campo",
    "botao_enviar": "#enviar",
}

SELETORES_PERGUNTAS = {
    "item_pergunta": ".card-pergunta",
    "texto_pergunta": ".pergunta-texto",
    "produto": ".anuncio",
    "nome_cliente": ".autor",
    "botao_abrir_resposta": ".btn-responder",
    "campo_resposta": "textarea.resp",
    "botao_enviar": ".btn-enviar",
}


@pytest.fixture
def pasta_config(tmp_path: Path):
    """Cria um config.yaml de teste com uma loja Shopee (chat) e uma Mercado Livre (perguntas)."""

    def criar(simulacao: bool = False, chat_query: str = "", whatsapp_ativo: bool = False,
              seletores_chat: dict | None = None) -> Path:
        shutil.copy(RAIZ / "mensagens_padrao.yaml", tmp_path / "mensagens_padrao.yaml")
        cfg = {
            "intervalo_minutos": 30,
            "modo_simulacao": simulacao,
            "ia": {"modelo": "claude-opus-5-5"},
            "navegador": {"modo": "perfil", "pasta_perfis": "perfis", "invisivel": True,
                          "executavel": caminho_chromium() or "", "canal": "" if caminho_chromium() else "chrome"},
            "whatsapp": {"ativo": whatsapp_ativo, "numero_dono": "5511999999999"},
            "respostas": {"enviar_aguarde_ao_escalar": True},
            "lojas": [
                {"id": "shopee_teste", "nome": "Loja Teste", "plataforma": "shopee", "perfil": "teste",
                 "informacoes": "Postamos em até 2 dias úteis."},
                {"id": "ml_teste", "nome": "Loja Teste ML", "plataforma": "mercadolivre", "perfil": "teste",
                 "canais": ["perguntas"]},
            ],
        }
        (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
        calib = tmp_path / "dados" / "seletores"
        calib.mkdir(parents=True, exist_ok=True)
        (calib / "shopee.chat.yaml").write_text(yaml.safe_dump({
            "url": url_fixture("chat.html", chat_query), "espera_carregar_ms": 300,
            "seletores": seletores_chat or SELETORES_CHAT}), encoding="utf-8")
        (calib / "mercadolivre.perguntas.yaml").write_text(yaml.safe_dump({
            "url": url_fixture("perguntas.html"), "espera_carregar_ms": 300,
            "seletores": SELETORES_PERGUNTAS}), encoding="utf-8")
        return tmp_path / "config.yaml"

    return criar
