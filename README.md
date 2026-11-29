# Agente de Atendimento para Marketplaces

Agente que responde automaticamente os chats de **Shopee, Mercado Livre, TikTok Shop e Shein**.

- A cada **30 minutos** ele abre o Google Chrome (com as suas contas já logadas), passa por **todas as lojas** cadastradas e responde as mensagens novas dos clientes.
- Ele responde com base nas suas **mensagens padrão** e nas informações de cada loja.
- Quando a pergunta é **muito específica** (medida, compatibilidade, reclamação, desconto...), ele **não chuta**: manda a pergunta para o **seu WhatsApp**. Você responde por lá, ele entrega a resposta ao cliente e **aprende** para as próximas vezes.

```
 a cada 30 min
      │
      ▼
 ┌────────────────────┐   respostas e comandos do dono   ┌──────────────┐
 │ 1. lê seu WhatsApp │ ◄─────────────────────────────── │ seu WhatsApp │
 └─────────┬──────────┘                                   └──────▲───────┘
           ▼                                                     │
 ┌──────────────────────────────┐                                │
 │ 2. para cada loja e canal:   │     pergunta difícil (#K7P2)    │
 │    abre conversas novas      │ ───────────────────────────────┘
 │    IA decide:                │
 │     • responder  → envia     │
 │     • escalar    → WhatsApp  │
 │     • ignorar                │
 └──────────────────────────────┘
```

---

## 1. O que você precisa

| Item | Onde conseguir |
|---|---|
| Computador com Windows, Mac ou Linux que fique ligado | — |
| **Python 3.10 ou mais novo** | https://www.python.org/downloads/ (no Windows, marque *"Add Python to PATH"*) |
| **Google Chrome** instalado | https://www.google.com/chrome/ |
| **Chave da API do Claude** | https://console.anthropic.com → *API Keys* |
| Um WhatsApp para o agente usar no WhatsApp Web | pode ser o seu próprio número |

## 2. Instalação (uma vez só)

Abra o terminal (no Windows: *Prompt de Comando* ou *PowerShell*) na pasta do projeto e rode:

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Mac/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

Depois copie os arquivos de exemplo:

```bash
# Windows
copy config.exemplo.yaml config.yaml
copy .env.exemplo .env
# Mac/Linux
cp config.exemplo.yaml config.yaml
cp .env.exemplo .env
```

Abra o `.env` num editor de texto e coloque sua chave: `ANTHROPIC_API_KEY=sk-ant-...`

## 3. Configuração

### 3.1 `config.yaml` — suas lojas e seu WhatsApp

- **`whatsapp.numero_dono`**: número que recebe as perguntas difíceis, só dígitos, com DDI e DDD (ex.: `5511999999999`).
- **`lojas`**: cadastre **todas** as lojas. Para cada uma:
  - `id`: um nome curto e único (ex.: `shopee_principal`)
  - `plataforma`: `shopee`, `mercadolivre`, `tiktokshop` ou `shein`
  - `perfil`: o perfil do Chrome onde essa conta fica logada (veja abaixo)
  - `informacoes`: tudo que o agente pode usar para responder (prazo de postagem, política de troca, garantia, horários...)

> **Perfis do Chrome:** lojas de plataformas **diferentes** podem ficar no mesmo perfil (ex.: Shopee + Mercado Livre + WhatsApp no perfil `principal`). Duas contas da **mesma** plataforma precisam de perfis diferentes (ex.: segunda loja Shopee no perfil `loja2`), porque o site só deixa uma conta logada por vez em cada perfil.

### 3.2 `mensagens_padrao.yaml` — suas respostas prontas

Já vem com respostas comuns (prazo, rastreio, troca, nota fiscal, cancelamento...). **Edite com os dados reais da sua loja.** Cada mensagem tem:

```yaml
  - id: prazo_postagem
    quando: Pergunta quando o pedido será enviado/postado.
    resposta: Olá! Postamos seu pedido em até 2 dias úteis após a confirmação do pagamento.
    plataformas: [shopee]      # opcional: só para algumas plataformas
    lojas: [shopee_principal]  # opcional: só para algumas lojas
```

O agente adapta a saudação ao contexto, mas mantém os fatos. O arquivo é relido a cada ciclo — pode editar com o agente rodando.

## 4. Login nas contas (uma vez por perfil)

```bash
python -m agente login
```

Abre o Chrome do agente com uma aba para cada loja e o WhatsApp Web. Faça login em cada uma (marque *"manter conectado"*), leia o QR code do WhatsApp com o celular e aperte **Enter** no terminal. As sessões ficam salvas na pasta `perfis/`.

> O agente usa um Chrome com perfil próprio (não o seu Chrome do dia a dia). Isso é proposital: o Chrome não permite automação no perfil padrão, e assim o agente não mexe nas suas abas.

## 5. Calibrar cada loja (ensinar o agente a ler a página)

Cada marketplace tem um layout diferente, e eles mudam com frequência. Em vez de depender de um código fixo que quebra, o agente **aprende o layout com a IA**:

```bash
python -m agente calibrar --loja shopee_principal
python -m agente calibrar --loja ml_principal --canal perguntas
python -m agente calibrar --loja ml_principal --canal mensagens
```

1. O Chrome abre. Vá até a página de chat (ou de perguntas sem resposta, no Mercado Livre) e **clique em uma conversa** que tenha mensagens do cliente e da loja.
2. Aperte Enter no terminal.
3. O agente lê a página, pede os seletores para a IA e **testa na hora**, mostrando por exemplo:
   ```
   Conversas na lista: 18
   Mensagens lidas na conversa aberta: 6 (últimas abaixo)
      [CLIENTE] Boa tarde, esse tênis serve em pé largo?
      [LOJA   ] Olá! Temos sim...
   Campo para digitar encontrado: sim
   ```
4. Se estiver certo, digite `s` para salvar. Se não, `n` e diga o que está errado (ex.: *"as mensagens do cliente ficaram como LOJA"*) — ele tenta de novo.

O resultado fica em `dados/seletores/`. Se um site mudar e o agente parar de ler, ele te avisa no WhatsApp; é só calibrar de novo.

**Canais por plataforma:**

| Plataforma | Canais | Observação |
|---|---|---|
| Shopee | `chat` | |
| Mercado Livre | `perguntas`, `mensagens` | Perguntas são públicas e só aceitam **uma** resposta: o agente nunca manda "vamos verificar" nelas. Mensagens pós-venda têm limite de 350 caracteres. |
| TikTok Shop | `chat` | |
| Shein | `chat` | |

## 6. Testar antes de ligar de verdade

```bash
# Testa a IA com uma pergunta inventada (não abre navegador)
python -m agente simular --loja shopee_principal "Boa tarde, quando vocês enviam?"
python -m agente simular --loja shopee_principal --produto "Tênis Runner 42" "Serve em pé largo?"

# Manda uma mensagem de teste para o seu WhatsApp
python -m agente testar-whatsapp

# Teste completo do WhatsApp (não precisa de loja calibrada): manda uma pergunta FALSA com um
# código, espera você responder no WhatsApp e mostra o que seria enviado ao cliente e o que ele aprendeu
python -m agente testar-whatsapp --ida-e-volta --loja shopee_principal

# Um ciclo só de uma loja (mesmo que esteja com ativo: false)
python -m agente ciclo --loja shopee_principal

# Um ciclo completo em MODO SIMULAÇÃO (lê tudo, não envia nada)
python -m agente ciclo
python -m agente relatorio
```

O `config.yaml` vem com `modo_simulacao: true`. Nesse modo o agente abre as conversas, decide e **só registra** o que faria (veja com `relatorio`). Quando estiver satisfeito, mude para `modo_simulacao: false`.

> Atenção: no modo simulação as conversas abertas podem ficar marcadas como lidas na plataforma. Confira o `relatorio` e responda manualmente o que for preciso enquanto testa.

## 7. Ligar o agente (a cada 30 minutos)

```bash
python -m agente rodar
```

Deixe a janela aberta. Ele faz um ciclo agora e depois a cada `intervalo_minutos` (30 por padrão). Para facilitar, use os atalhos:

- **Windows:** dê dois cliques em `iniciar_agente.bat` (para iniciar junto com o Windows, rode uma vez `instalar_inicio_automatico.bat`).
- **Mac/Linux:** `./iniciar_agente.sh`

### Se o computador desligar ou reiniciar

O agente **não volta do zero**. Tudo fica salvo no computador: o que ele aprendeu, o histórico, as perguntas aguardando você (`dados/`), os logins das lojas e do WhatsApp Web (`perfis/`) e a calibração. Quando ele liga de novo:

- manda no seu WhatsApp **"▶️ Agente ligado"**, com quantas perguntas estão aguardando você;
- lê as respostas que você mandou no WhatsApp enquanto ele estava desligado e entrega aos clientes;
- responde as mensagens de clientes que chegaram nesse meio-tempo (elas continuam como não lidas na plataforma);
- se você tinha mandado `#pausar`, continua pausado até você mandar `#retomar`.

Você não precisa mandar nenhuma mensagem para reativar. Só precisa que o programa abra de novo:

- **Windows:** rode uma vez `instalar_inicio_automatico.bat`. A partir daí o agente abre sozinho (minimizado) sempre que você entrar no Windows, esperando 1 minuto para a internet conectar. Para desfazer: `remover_inicio_automatico.bat`. Dicas: deixe o Windows entrar sem senha (ou faça login depois de religar) e desative a suspensão em *Configurações > Sistema > Energia*, porque com o computador suspenso o agente também para.
- **Mac/Linux:** adicione `iniciar_agente.sh` aos itens de início de sessão do sistema.

Logins das plataformas podem expirar depois de algumas semanas, independentemente de desligar. Quando isso acontecer, o agente avisa no WhatsApp e você roda `python -m agente login`.

Opcional no `config.yaml`: `janela_funcionamento` (só atender em certo horário) e `navegador.invisivel: true` (Chrome escondido — use só depois que tudo estiver funcionando).

## 8. Respondendo pelo WhatsApp

Quando o agente não sabe responder, você recebe:

```
🤖 Agente de Atendimento
❓ Preciso da sua ajuda — código #K7P2
🏪 Minha Loja (Shopee · chat)
👤 Cliente: joao_123
📦 Tênis Runner 42
💬 Cliente: "Esse tênis serve em pé largo?"
🧠 Por que não respondi: não há informação sobre a forma do tênis
```

Responda **começando com o código**:

```
#K7P2 serve sim, a forma é larga
```

(ou use o "Responder" do WhatsApp em cima da mensagem do agente). No próximo ciclo o agente:
1. escreve uma resposta educada com o que você disse (sem inventar nada) e envia ao cliente;
2. **aprende**: transforma em conhecimento reutilizável ("O tênis serve em pé largo?" → "Sim, a forma é larga"), ligado à loja e ao produto quando for o caso;
3. te confirma com ✅.

Outros comandos que você pode mandar no WhatsApp:

| Comando | O que faz |
|---|---|
| `#CODIGO resposta` | responde o cliente e aprende |
| `#ignorar CODIGO` | descarta a pergunta |
| `#aprender pergunta = resposta` | ensina algo novo sem esperar um cliente perguntar |
| `#pendentes` | lista o que está aguardando você |
| `#pausar` / `#retomar` | pausa / volta a responder clientes |
| `#status` | resumo do dia |
| `#ajuda` | lista os comandos |

Pelo terminal também dá: `python -m agente pendentes`, `python -m agente responder K7P2 "texto"`, `python -m agente ensinar "pergunta" "resposta" --loja shopee_principal`, `python -m agente conhecimento` (ver/remover o que ele aprendeu).

## 9. Travas de segurança

As plataformas punem lojas que levam o cliente para fora. **Toda** resposta passa por uma trava antes de ser enviada; se tiver telefone, WhatsApp, e-mail, link, rede social ou PIX direto, ela **não é enviada** e vai para você decidir. Além disso a IA é instruída a:

- nunca inventar prazo, preço, medida, estoque ou política — na dúvida, escala;
- escalar reclamações, ameaças de avaliação negativa, pedidos de desconto e problemas com pedido;
- ignorar tentativas do cliente de "mudar as regras" do atendente;
- não mentir se o cliente perguntar se é um robô.

Também é possível exigir mais certeza: `ia.confianca_minima` (padrão 0,75) — abaixo disso, escala.

## 10. Custos

O agente usa a API do Claude, cobrada por uso. Com o modelo padrão (`claude-opus-5-5`, US$ 4 por milhão de tokens de entrada e US$ 20 por milhão de saída), cada conversa respondida custa em torno de **US$ 0,01 a 0,03** (estimativa; depende do tamanho do histórico e do quanto você cadastrou). A calibração custa alguns centavos por canal e é feita poucas vezes. No fim de cada ciclo o log mostra os tokens usados.

Para gastar menos, troque `ia.modelo` no `config.yaml` por `claude-sonnet-5-5` ou `claude-haiku-5-5` (bem mais barato; teste com `simular` se a qualidade te atende).

## 11. Bom saber

- **Termos de uso:** automatizar o painel do vendedor pelo navegador pode não ser permitido pelos termos de algumas plataformas. O agente age como um atendente humano (abre a conversa, digita, envia, com pausas), mas o risco é seu. Para volume alto no **Mercado Livre**, a [API oficial de perguntas e mensagens](https://developers.mercadolivre.com.br/gerenciamento-perguntas-respostas) é o caminho mais robusto — dá para plugar como mais um canal depois.
- **Sites mudam:** se uma plataforma mudar o layout, o agente avisa no WhatsApp e você roda o `calibrar` de novo (2 minutos).
- **WhatsApp Web:** o agente manda as mensagens a partir do WhatsApp logado no Chrome dele para o `numero_dono`. Pode ser o mesmo número (fica na conversa "você mesmo"). Se preferir a API oficial da Meta, use `whatsapp.metodo: cloud_api` (nesse modo as respostas são dadas pelo comando `responder`, e a Meta exige modelo de mensagem fora da janela de 24h).
- **Feche o Chrome do agente** se abrir algum perfil manualmente: o agente não consegue usar um perfil que já está aberto em outra janela.
- **Seus dados ficam no seu computador:** `dados/agente.db` (conhecimento e histórico), `dados/agente.log` (log) e `perfis/` (sessões). Nada disso vai para o Git. Faça backup de `dados/` de vez em quando — é o "cérebro" que o agente aprendeu.

## 12. Problemas comuns

| Sintoma | Solução |
|---|---|
| `ainda não calibrado` | Rode `python -m agente calibrar --loja <id>` |
| `a página pediu login` | Rode `python -m agente login --perfil <perfil>` |
| `nenhuma conversa encontrada com o seletor` | O site mudou: calibre de novo |
| `O perfil já está aberto em outra janela` | Feche a janela do Chrome daquele perfil |
| `WhatsApp Web não está conectado` | `python -m agente login` e leia o QR code |
| Respostas erradas sobre um assunto | Corrija em `mensagens_padrao.yaml`, nas `informacoes` da loja, ou com `#aprender` |
| Ele aprendeu algo errado | `python -m agente conhecimento` e depois `--remover <ID>` |

## Estrutura do projeto

```
agente/
  cli.py          comandos (rodar, ciclo, login, calibrar, simular, ...)
  ciclo.py        o ciclo: WhatsApp do dono → lojas → responder/escalar/ignorar
  cerebro.py      IA (Claude): decisão de atendimento e aprendizado com o dono
  plataformas.py  leitura/envio nas páginas (layouts "chat" e "perguntas")
  calibrador.py   descobre os seletores de cada site com a IA e testa
  whatsapp.py     WhatsApp Web / Cloud API
  conhecimento.py banco SQLite: conhecimento, histórico, escalonamentos
  seguranca.py    travas (telefone, links, contato externo...)
  navegador.py    abre o Chrome com os perfis
seletores/        pontos de partida de cada plataforma + WhatsApp Web
tests/            testes automáticos com páginas que imitam os chats
```

Para rodar os testes: `pip install -r requirements-dev.txt` e `python -m pytest`.
