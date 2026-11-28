"""Calibração: descobre, com ajuda da IA, os seletores de cada página de atendimento.

Fluxo: o agente abre o Chrome, você deixa a página de chat/perguntas aberta (com uma conversa
selecionada), o agente lê a estrutura da página, pede à IA os seletores, testa na hora e mostra
o que conseguiu ler. Se estiver certo, salva em dados/seletores/<plataforma>.<canal>.yaml.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Callable

from playwright.sync_api import Page

from .cerebro import Cerebro
from .config import CAMPOS_CHAT, CAMPOS_PERGUNTAS, Canal, Config, Loja, salvar_calibracao
from .navegador import Navegador
from .plataformas import AdaptadorChat, AdaptadorPerguntas, _primeira_linha, _texto

log = logging.getLogger(__name__)

LIMITE_DOM = 350_000  # caracteres enviados à IA (~90 mil tokens)

JS_DOM_COMPACTO = r"""
(limite) => {
  const ATTRS = ['id','class','role','aria-label','aria-selected','placeholder','contenteditable','type','name',
                 'title','href','alt'];
  const PULAR = new Set(['SCRIPT','STYLE','NOSCRIPT','SVG','PATH','LINK','META','TEMPLATE','HEAD']);
  const linhas = []; let total = 0;
  const pad = (n) => ' '.repeat(Math.min(n, 30));
  const add = (l) => { linhas.push(l); total += l.length + 1; };
  const attrs = (el) => {
    let s = '';
    for (const a of el.attributes) {
      if (ATTRS.includes(a.name) || a.name.startsWith('data-') || a.name.startsWith('aria-')) {
        let v = (a.value || '').replace(/"/g, "'");
        if (v.length > 100) v = v.slice(0, 100) + '…';
        s += ' ' + a.name + '="' + v + '"';
      }
    }
    return s;
  };
  const visivel = (el) => {
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const andar = (no, nivel) => {
    if (total > limite) return;
    if (no.nodeType === 3) {
      const t = (no.textContent || '').replace(/\s+/g, ' ').trim();
      if (t) add(pad(nivel) + '"' + t.slice(0, 90) + '"');
      return;
    }
    if (no.nodeType !== 1) return;
    const T = no.tagName.toUpperCase();
    if (PULAR.has(T) || !visivel(no)) return;
    add(pad(nivel) + '<' + no.tagName.toLowerCase() + attrs(no) + (T === 'IMG' ? ' /' : '') + '>');
    if (T === 'IMG') return;
    const filhos = [...(no.shadowRoot ? no.shadowRoot.childNodes : []), ...no.childNodes];
    const elementos = filhos.filter(f => f.nodeType === 1);
    if (elementos.length > 14) {
      const manter = new Set([...elementos.slice(0, 5), ...elementos.slice(-8)]);
      let omitidos = 0;
      for (const f of filhos) {
        if (f.nodeType === 1 && !manter.has(f)) { omitidos++; continue; }
        andar(f, nivel + 1);
      }
      add(pad(nivel + 1) + '… (' + omitidos + ' elementos parecidos omitidos)');
    } else {
      for (const f of filhos) andar(f, nivel + 1);
    }
  };
  andar(document.body, 0);
  return linhas.join('\n');
}
"""

INSTRUCOES = {
    "chat": """A página mostra a central de mensagens de um vendedor: uma lista de conversas com compradores e uma conversa aberta.
Devolva seletores CSS para:
- item_conversa: um elemento por conversa na lista (clicável). Obrigatório.
- nao_lida: seletor RELATIVO ao item_conversa que só existe quando a conversa tem mensagem não lida (bolinha/contador). "" se não der para identificar.
- nome_cliente: elemento no topo da conversa aberta com o nome do comprador. "" se não houver.
- produto: elemento na conversa aberta com o card do produto/pedido. "" se não houver.
- mensagem: TODAS as bolhas de mensagem da conversa aberta (dos dois lados), um elemento por mensagem. Obrigatório.
- mensagem_cliente: apenas as bolhas enviadas pelo comprador (geralmente à esquerda). "" se não der para distinguir pela marcação.
- mensagem_loja: apenas as bolhas enviadas pela loja (geralmente à direita). "" se não der para distinguir.
- texto_mensagem: seletor RELATIVO à bolha que pega só o texto (sem horário/status). "" para usar o texto inteiro da bolha.
- campo_mensagem: a caixa onde se digita a mensagem (textarea ou contenteditable). Obrigatório.
- botao_enviar: o botão de enviar. "" se a página envia com Enter.""",
    "perguntas": """A página mostra a lista de perguntas de compradores sem resposta, cada uma com seu campo para responder.
Devolva seletores CSS para:
- item_pergunta: um elemento (card) por pergunta. Obrigatório.
- texto_pergunta: RELATIVO ao item, o texto da pergunta do comprador. Obrigatório.
- produto: RELATIVO ao item, o título do anúncio/produto. "" se não houver.
- nome_cliente: RELATIVO ao item, o nome/apelido de quem perguntou. "" se não houver.
- botao_abrir_resposta: RELATIVO ao item, botão que abre o campo de resposta (se o campo não aparece direto). "" se não precisar.
- campo_resposta: RELATIVO ao item, o campo (textarea) da resposta. Obrigatório.
- botao_enviar: RELATIVO ao item, o botão que envia a resposta (ex.: "Responder"). "" se envia com Enter.""",
}

REGRAS_SELETORES = """Você é especialista em automação web. Recebe uma versão resumida do HTML de uma página (só elementos visíveis; listas longas aparecem com itens omitidos) e devolve seletores CSS robustos.
Regras:
- Use CSS válido. Pode usar :has(), :not(), [atributo*="parte"]. Não use XPath nem pseudo-seletores do Playwright.
- Prefira atributos estáveis: data-*, aria-*, role, placeholder, id legível, e partes semânticas de classes ([class*="message"]).
- Evite classes geradas aleatoriamente (ex.: "css-1x9ab2", "_3Hq8z", "sc-bdVaJa") a menos que não haja alternativa.
- O seletor deve casar com TODOS os elementos do tipo pedido, e só com eles.
- Se um campo opcional não existir na página, devolva "".
- Em observacoes, explique em uma ou duas frases as escolhas e qualquer dúvida."""


def _esquema(layout: str) -> dict[str, Any]:
    campos = CAMPOS_CHAT if layout == "chat" else CAMPOS_PERGUNTAS
    props = {c: {"type": "string"} for c in campos}
    props["observacoes"] = {"type": "string"}
    return {"type": "object", "properties": props, "required": [*campos, "observacoes"], "additionalProperties": False}


def capturar_dom(pagina: Page, limite: int = LIMITE_DOM) -> str:
    partes = []
    restante = limite
    for i, frame in enumerate(pagina.frames):
        if restante < 5000:
            break
        try:
            dom = frame.evaluate(JS_DOM_COMPACTO, restante)
        except Exception as e:
            log.debug("Frame %s ignorado: %s", frame.url, e)
            continue
        if not dom.strip():
            continue
        partes.append(f"===== FRAME {i} ({'principal' if frame == pagina.main_frame else 'iframe'}) {frame.url}\n{dom}")
        restante -= len(dom)
    return "\n\n".join(partes)


def pedir_seletores(cerebro: Cerebro, layout: str, dom: str, url: str, feedback: str = "",
                    anteriores: dict[str, str] | None = None) -> dict[str, str]:
    conteudo = [f"URL: {url}", INSTRUCOES[layout]]
    if anteriores:
        conteudo.append(f"Tentativa anterior (estava errada): {anteriores}")
    if feedback:
        conteudo.append(f"O usuário testou e disse o que está errado: {feedback}")
    conteudo.append(f"HTML resumido:\n{dom}")
    system = [{"type": "text", "text": REGRAS_SELETORES}]
    return cerebro.chamar_json(system, "\n\n".join(conteudo), _esquema(layout), esforco="high", max_tokens=16000)


def validar(loja: Loja, canal: Canal, pagina: Page, seletores: dict[str, str]) -> tuple[bool, list[str]]:
    """Testa os seletores na página aberta e devolve (funcionou?, linhas de relatório)."""
    teste = replace(canal, seletores={k: seletores.get(k, "") for k in canal.seletores})
    rel: list[str] = []
    ok = True
    try:
        if canal.layout == "chat":
            ad = AdaptadorChat(loja, teste, pagina)
            frame = ad.frame_com(teste.seletores["item_conversa"], espera_s=3)
            n_itens = frame.locator(teste.seletores["item_conversa"]).count()
            rel.append(f"Conversas na lista: {n_itens}")
            for i in range(min(n_itens, 3)):
                rel.append(f"   • {_primeira_linha(frame.locator(teste.seletores['item_conversa']).nth(i).inner_text())[:60]}")
            if teste.seletores.get("nao_lida"):
                n = frame.locator(teste.seletores["item_conversa"]).filter(
                    has=frame.locator(teste.seletores["nao_lida"])).count()
                rel.append(f"Conversas marcadas como não lidas: {n}")
            msgs = ad._ler_mensagens(frame)
            rel.append(f"Mensagens lidas na conversa aberta: {len(msgs)} (últimas abaixo)")
            for m in msgs[-6:]:
                rel.append(f"   [{m.autor.upper():7}] {m.texto[:80]}")
            if teste.seletores.get("nome_cliente"):
                rel.append(f"Nome do cliente: {_texto(frame.locator(teste.seletores['nome_cliente']))[:60]}")
            n_campo = frame.locator(teste.seletores["campo_mensagem"]).count()
            rel.append(f"Campo para digitar encontrado: {'sim' if n_campo else 'NÃO'}")
            ok = n_itens > 0 and len(msgs) > 0 and n_campo > 0
            if msgs and len({m.autor for m in msgs}) == 1:
                rel.append("⚠ Todas as mensagens ficaram com o mesmo autor. Confira se há mensagens dos dois lados.")
        else:
            ad2 = AdaptadorPerguntas(loja, teste, pagina)
            frame = ad2.frame_com(teste.seletores["item_pergunta"], espera_s=3)
            itens = frame.locator(teste.seletores["item_pergunta"])
            n = itens.count()
            rel.append(f"Perguntas encontradas: {n}")
            for i in range(min(n, 4)):
                c = ad2._montar(frame, itens.nth(i))
                if c:
                    rel.append(f"   • {c.extra['pergunta'][:80]}  |  produto: {c.produto[:40]}")
            ok = n > 0
            if n == 0:
                rel.append("⚠ Nenhuma pergunta encontrada. Deixe pelo menos uma pergunta sem resposta visível.")
    except Exception as e:
        ok = False
        rel.append(f"Erro testando os seletores: {e}")
    return ok, rel


def calibrar(cfg: Config, loja_id: str, nome_canal: str | None, cerebro: Cerebro,
             perguntar: Callable[[str], str] = input) -> None:
    loja = cfg.loja(loja_id)
    canais = [c for c in loja.canais if nome_canal in (None, c.nome)]
    if not canais:
        raise SystemExit(f"Canal '{nome_canal}' não existe na loja {loja_id}: {[c.nome for c in loja.canais]}")
    with Navegador(cfg.navegador) as nav:
        pagina = nav.nova_pagina(loja.perfil)
        for canal in canais:
            print(f"\n=== Calibrando {loja.nome} ({loja.nome_plataforma}) — canal '{canal.nome}' ===")
            if canal.url:
                try:
                    pagina.goto(canal.url, wait_until="domcontentloaded", timeout=60_000)
                except Exception as e:
                    print(f"(Não consegui abrir {canal.url}: {e})")
            if canal.layout == "chat":
                print("No Chrome que abriu: vá até a página de mensagens/chat com compradores e CLIQUE em uma "
                      "conversa que tenha mensagens do cliente e da loja.")
            else:
                print("No Chrome que abriu: vá até a página de perguntas SEM RESPOSTA (deixe ao menos uma visível).")
            perguntar("Quando a página estiver pronta, aperte Enter aqui... ")
            feedback, anteriores = "", None
            while True:
                print("Lendo a página e pedindo os seletores para a IA (pode levar 1-2 minutos)...")
                dom = capturar_dom(pagina)
                sugestao = pedir_seletores(cerebro, canal.layout, dom, pagina.url, feedback, anteriores)
                obs = sugestao.pop("observacoes", "")
                ok, relatorio = validar(loja, canal, pagina, sugestao)
                print("\nSeletores sugeridos:")
                for k, v in sugestao.items():
                    print(f"  {k}: {v}")
                if obs:
                    print(f"Observações da IA: {obs}")
                print("\nTeste na página:")
                print("\n".join(relatorio))
                if not ok:
                    print("\n⚠ O teste falhou em pontos obrigatórios.")
                resp = perguntar("\n[s] salvar  [n] tentar de novo  [q] pular este canal: ").strip().lower()
                if resp.startswith("s"):
                    url = perguntar(f"Endereço que o agente deve abrir para este canal (Enter para usar o atual)\n"
                                    f"[{pagina.url}]: ").strip() or pagina.url
                    destino = salvar_calibracao(cfg, loja.plataforma, canal.nome, {
                        "url": url, "layout": canal.layout, "seletores": sugestao})
                    print(f"✅ Salvo em {destino}")
                    break
                if resp.startswith("q"):
                    break
                feedback = perguntar("O que está errado? (ex.: 'as mensagens do cliente ficaram como LOJA'): ")
                anteriores = sugestao
