"""Leitura e validação do config.yaml, das mensagens padrão e dos seletores de cada plataforma."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parent.parent
PASTA_SELETORES_PADRAO = RAIZ / "seletores"

PLATAFORMAS = {
    "shopee": "Shopee",
    "mercadolivre": "Mercado Livre",
    "tiktokshop": "TikTok Shop",
    "shein": "Shein",
}

CAMPOS_CHAT = [
    "item_conversa", "nao_lida", "nome_cliente", "mensagem", "mensagem_cliente",
    "mensagem_loja", "texto_mensagem", "campo_mensagem", "botao_enviar", "produto",
]
CAMPOS_PERGUNTAS = [
    "item_pergunta", "texto_pergunta", "produto", "nome_cliente", "botao_abrir_resposta",
    "campo_resposta", "botao_enviar",
]


class ErroConfig(Exception):
    pass


@dataclass
class Canal:
    """Uma página de atendimento de uma loja (ex.: 'chat' da Shopee, 'perguntas' do Mercado Livre)."""

    nome: str
    url: str
    layout: str  # "chat" ou "perguntas"
    seletores: dict[str, str]
    limite_caracteres: int = 1000
    aceita_aguarde: bool = True
    espera_carregar_ms: int = 4000
    max_itens: int = 30
    somente_nao_lidas: bool = True
    autor_por_posicao: bool = True

    def calibrado(self) -> bool:
        obrig = ["item_conversa", "mensagem", "campo_mensagem"] if self.layout == "chat" else [
            "item_pergunta", "texto_pergunta", "campo_resposta"]
        return all(self.seletores.get(c) for c in obrig)


@dataclass
class Loja:
    id: str
    nome: str
    plataforma: str
    perfil: str
    informacoes: str
    canais: list[Canal]
    ativo: bool = True

    @property
    def nome_plataforma(self) -> str:
        return PLATAFORMAS.get(self.plataforma, self.plataforma)


@dataclass
class Config:
    caminho: Path
    pasta_dados: Path
    intervalo_minutos: int
    modo_simulacao: bool
    janela: dict[str, str] | None
    ia: dict[str, Any]
    navegador: dict[str, Any]
    whatsapp: dict[str, Any]
    respostas: dict[str, Any]
    lojas: list[Loja]
    mensagens_padrao: list[dict[str, Any]] = field(default_factory=list)
    bruto: dict[str, Any] = field(default_factory=dict)

    def loja(self, loja_id: str) -> Loja:
        for loja in self.lojas:
            if loja.id == loja_id:
                return loja
        raise ErroConfig(f"Loja '{loja_id}' não existe no config. Lojas: {[l.id for l in self.lojas]}")

    @property
    def pasta_seletores_calibrados(self) -> Path:
        return self.pasta_dados / "seletores"


def _mesclar(base: dict, extra: dict | None) -> dict:
    resultado = copy.deepcopy(base)
    for chave, valor in (extra or {}).items():
        if isinstance(valor, dict) and isinstance(resultado.get(chave), dict):
            resultado[chave] = _mesclar(resultado[chave], valor)
        elif valor is not None:
            resultado[chave] = valor
    return resultado


def _ler_yaml(caminho: Path) -> dict:
    if not caminho.exists():
        return {}
    with caminho.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def arquivo_calibrado(pasta_dados: Path, plataforma: str, canal: str) -> Path:
    return pasta_dados / "seletores" / f"{plataforma}.{canal}.yaml"


def carregar_plataforma(plataforma: str, pasta_dados: Path) -> dict:
    """Seletores padrão do repositório + o que a calibração salvou em dados/seletores."""
    base = _ler_yaml(PASTA_SELETORES_PADRAO / f"{plataforma}.yaml")
    if not base:
        raise ErroConfig(f"Plataforma '{plataforma}' desconhecida. Use uma de: {', '.join(PLATAFORMAS)}")
    canais = base.get("canais", {})
    for nome_canal in list(canais):
        calibrado = _ler_yaml(arquivo_calibrado(pasta_dados, plataforma, nome_canal))
        canais[nome_canal] = _mesclar(canais[nome_canal], calibrado)
    return base


def _montar_canal(nome: str, dados: dict) -> Canal:
    layout = dados.get("layout", "chat")
    if layout not in ("chat", "perguntas"):
        raise ErroConfig(f"Canal '{nome}': layout deve ser 'chat' ou 'perguntas'")
    campos = CAMPOS_CHAT if layout == "chat" else CAMPOS_PERGUNTAS
    seletores = {c: (dados.get("seletores", {}) or {}).get(c) or "" for c in campos}
    return Canal(
        nome=nome,
        url=dados.get("url", ""),
        layout=layout,
        seletores=seletores,
        limite_caracteres=int(dados.get("limite_caracteres", 1000)),
        aceita_aguarde=bool(dados.get("aceita_aguarde", layout == "chat")),
        espera_carregar_ms=int(dados.get("espera_carregar_ms", 4000)),
        max_itens=int(dados.get("max_itens", 30)),
        somente_nao_lidas=bool(dados.get("somente_nao_lidas", True)),
        autor_por_posicao=bool(dados.get("autor_por_posicao", True)),
    )


def carregar_config(caminho: str | Path = "config.yaml") -> Config:
    caminho = Path(caminho).resolve()
    if not caminho.exists():
        raise ErroConfig(
            f"Arquivo {caminho} não encontrado. Copie config.exemplo.yaml para config.yaml e edite."
        )
    bruto = _ler_yaml(caminho)
    base_dir = caminho.parent
    pasta_dados = (base_dir / bruto.get("pasta_dados", "dados")).resolve()
    pasta_dados.mkdir(parents=True, exist_ok=True)

    ia = _mesclar({
        "modelo": "claude-opus-5-5",
        "esforco": "low",
        "confianca_minima": 0.75,
        "max_conhecimento_no_prompt": 25,
    }, bruto.get("ia"))
    navegador = _mesclar({
        "modo": "perfil",
        "pasta_perfis": "perfis",
        "canal": "chrome",
        "executavel": "",
        "cdp_url": "http://localhost:9222",
        "invisivel": False,
    }, bruto.get("navegador"))
    navegador["pasta_perfis"] = str((base_dir / navegador["pasta_perfis"]).resolve())
    whatsapp = _mesclar({
        "ativo": True,
        "metodo": "web",
        "perfil": "principal",
        "numero_dono": "",
        "cloud_api": {"token_env": "WHATSAPP_TOKEN", "phone_number_id": "", "versao": "v21.0"},
    }, bruto.get("whatsapp"))
    whatsapp["numero_dono"] = "".join(ch for ch in str(whatsapp.get("numero_dono", "")) if ch.isdigit())
    respostas = _mesclar({
        "mensagem_aguarde": "Olá! Recebemos sua mensagem e já estamos verificando. Em breve te respondemos 😊",
        "enviar_aguarde_ao_escalar": True,
        "polir_resposta_do_dono": True,
        "assinatura": "",
    }, bruto.get("respostas"))

    lojas: list[Loja] = []
    ids_vistos: set[str] = set()
    for item in bruto.get("lojas") or []:
        loja_id = str(item.get("id", "")).strip()
        if not loja_id:
            raise ErroConfig("Toda loja precisa de um 'id' (ex.: shopee_principal)")
        if loja_id in ids_vistos:
            raise ErroConfig(f"id de loja repetido: {loja_id}")
        ids_vistos.add(loja_id)
        plataforma = str(item.get("plataforma", "")).strip().lower()
        dados_plat = carregar_plataforma(plataforma, pasta_dados)
        canais_disp = dados_plat.get("canais", {})
        escolhidos = item.get("canais") or list(canais_disp)
        ajustes = item.get("ajustes_canais") or {}
        canais = []
        for nome_canal in escolhidos:
            if nome_canal not in canais_disp:
                raise ErroConfig(f"Loja {loja_id}: canal '{nome_canal}' não existe em {plataforma}. "
                                 f"Disponíveis: {list(canais_disp)}")
            canais.append(_montar_canal(nome_canal, _mesclar(canais_disp[nome_canal], ajustes.get(nome_canal))))
        lojas.append(Loja(
            id=loja_id,
            nome=str(item.get("nome") or loja_id),
            plataforma=plataforma,
            perfil=str(item.get("perfil") or "principal"),
            informacoes=str(item.get("informacoes") or "").strip(),
            canais=canais,
            ativo=bool(item.get("ativo", True)),
        ))
    if not lojas:
        raise ErroConfig("Nenhuma loja cadastrada em 'lojas' no config.yaml")

    if whatsapp["ativo"] and not whatsapp["numero_dono"]:
        raise ErroConfig("Informe whatsapp.numero_dono (com DDI e DDD, ex.: 5511999999999) ou desative o WhatsApp")

    arquivo_msgs = base_dir / bruto.get("arquivo_mensagens_padrao", "mensagens_padrao.yaml")
    mensagens = (_ler_yaml(arquivo_msgs).get("mensagens") or [])
    for m in mensagens:
        if not m.get("id") or not m.get("resposta"):
            raise ErroConfig(f"Mensagem padrão sem 'id' ou 'resposta' em {arquivo_msgs}: {m}")

    return Config(
        caminho=caminho,
        pasta_dados=pasta_dados,
        intervalo_minutos=int(bruto.get("intervalo_minutos", 30)),
        modo_simulacao=bool(bruto.get("modo_simulacao", True)),
        janela=bruto.get("janela_funcionamento") or None,
        ia=ia,
        navegador=navegador,
        whatsapp=whatsapp,
        respostas=respostas,
        lojas=lojas,
        mensagens_padrao=mensagens,
        bruto=bruto,
    )


def salvar_calibracao(cfg: Config, plataforma: str, canal: str, dados: dict) -> Path:
    destino = arquivo_calibrado(cfg.pasta_dados, plataforma, canal)
    destino.parent.mkdir(parents=True, exist_ok=True)
    with destino.open("w", encoding="utf-8") as f:
        f.write("# Gerado por: python -m agente calibrar  (pode editar à mão)\n")
        yaml.safe_dump(dados, f, allow_unicode=True, sort_keys=False)
    return destino
