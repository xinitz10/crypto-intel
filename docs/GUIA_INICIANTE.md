# Guia do iniciante — ambiente e conceitos

Este guia leva você do zero até rodar os testes do projeto no seu computador. Siga na ordem. Cada passo diz o que deve aparecer na tela. Se algo der diferente, copie a mensagem de erro inteira e me envie.

---

## Parte 1 — Preparar o Windows (uma vez só)

### 1.1 Instalar o WSL2 (Linux dentro do Windows)
**O que é:** o WSL2 roda um Linux de verdade dentro do Windows. O projeto roda em Linux, igual ao servidor (VPS) onde ele vai rodar 24h no futuro.

1. Abra o menu Iniciar, digite **PowerShell**, clique com o botão direito e escolha **Executar como administrador**.
2. Digite e aperte Enter:
   ```powershell
   wsl --install -d Ubuntu
   ```
3. Reinicie o computador quando pedir.
4. Depois de reiniciar, abra **Ubuntu** pelo menu Iniciar. Ele pede um nome de usuário e uma senha (do Linux, pode ser diferente da do Windows). Guarde essa senha.

✅ Deu certo se aparecer algo como `seunome@PC:~$`. Esse é o **terminal**: o lugar onde você digita comandos.

> A partir daqui, **todos os comandos são digitados no terminal do Ubuntu**, não no PowerShell.

### 1.2 Instalar o Docker Desktop
**O que é:** o Docker roda programas em "caixas" isoladas (contêineres). Vamos usá-lo para o banco de dados PostgreSQL, sem precisar instalar o banco no seu Windows.

1. Baixe o Docker Desktop em <https://www.docker.com/products/docker-desktop/> e instale.
2. Abra o Docker Desktop → **Settings** → **Resources** → **WSL integration** → ligue a opção do **Ubuntu** → **Apply & restart**.
3. No terminal do Ubuntu:
   ```bash
   docker --version
   ```
✅ Deu certo se mostrar `Docker version ...`.

### 1.3 Instalar ferramentas básicas
```bash
sudo apt update && sudo apt install -y git make
```
(Ele pede a senha do Linux que você criou. Ao digitar, nada aparece na tela; é normal.)

### 1.4 Instalar o uv
**O que é:** o `uv` instala a versão certa do Python e todas as bibliotecas do projeto, sempre nas mesmas versões. Isso garante que o projeto funcione igual no seu PC, no CI e no servidor.

Siga a instrução para Linux em <https://docs.astral.sh/uv/getting-started/installation/>. Depois **feche e abra o terminal** e confira:
```bash
uv --version
```
✅ Deu certo se mostrar `uv 0.x.x`.

### 1.5 Conectar o git ao GitHub
**O que é:** o **git** guarda o histórico de todas as mudanças do código. Cada "foto" desse histórico é um **commit**. O **GitHub** guarda uma cópia na nuvem; o repositório `crypto-intel` é privado (só você vê).

```bash
git config --global user.name "Seu Nome"
git config --global user.email "seu-email-do-github"
```
Para baixar o repositório privado, a forma mais simples é o GitHub CLI:
```bash
sudo apt install -y gh
gh auth login
```
Escolha: **GitHub.com → HTTPS → Yes → Login with a web browser**.

- Ele mostra um código (ex.: `7E5D-6DA1`). **Anote; não use Ctrl+C** (no terminal, Ctrl+C cancela o comando).
- Aperte Enter. O Ubuntu não consegue abrir o navegador sozinho e mostra um aviso; é normal. **Deixe o terminal esperando.**
- No navegador do Windows, abra `github.com/login/device`, digite o código e autorize.
- Volte ao terminal e espere `✓ Logged in as ...`. Confira com `gh auth status`.

---

## Parte 2 — Baixar e testar o projeto

```bash
cd ~
gh repo clone xinitz10/crypto-intel
cd crypto-intel
uv sync --frozen
```
✅ `uv sync` termina sem erro vermelho (pode levar 1–2 minutos na primeira vez).

### Rodar todas as verificações
```bash
make check
```
**O que acontece:** quatro verificadores rodam em sequência:
| Ferramenta | O que verifica |
|---|---|
| `ruff` | estilo e erros comuns no código |
| `pyright` | se os tipos de dados batem (ex.: não misturar texto com número) |
| `lint-imports` | se as regras de arquitetura estão sendo respeitadas (ex.: estratégia não pode mandar ordem) |
| `pytest` | os testes automáticos |

✅ Deu certo se a última linha for parecida com `19 passed`.

### Validar a configuração
```bash
uv run ci config check
```
✅ Aparece uma linha com `"event": "config_valid"` e um `config_hash` (uma "impressão digital" da configuração; muda se qualquer parâmetro mudar).

### Subir o banco de dados
```bash
cp .env.example .env
nano .env        # troque change-me por uma senha sua; salve com Ctrl+O, Enter, Ctrl+X
docker compose up -d postgres
docker compose ps
```
✅ A coluna STATUS do `postgres` mostra `healthy`. Logo após subir aparece `health: starting`; espere uns 20 segundos e rode `docker compose ps` de novo.

Para desligar: `docker compose down` (os dados ficam guardados).

> O arquivo `.env` guarda senhas e **nunca** vai para o GitHub (ele está no `.gitignore`).

---

## Parte 2b — Baixar dados de mercado

```bash
uv run ci data download BTCUSDT --interval 1h --start 2023-01 --end 2026-10
uv run ci data summary BTCUSDT --interval 1h
```
Também dá para baixar dados dos contratos futuros (usados só para análise, nunca para operar):
```bash
uv run ci data funding BTCUSDT --start 2020-01 --end 2026-12
uv run ci data metrics BTCUSDT --start 2023-01 --end 2026-12
uv run ci data summary BTCUSDT --dataset funding
uv run ci data summary BTCUSDT --dataset metrics
```
Para a estratégia C2, um comando só baixa funding e contratos em aberto de todas as moedas do universo que têm contrato perpétuo, apenas nos meses em que estavam no universo (precisa do `ci universe build` antes; leva de minutos a algumas horas na primeira vez):
```bash
uv run ci data posicionamento --start 2023-01 --end 2026-11
```
Índice de Medo e Ganância (0 = medo extremo, 100 = ganância extrema), histórico diário inteiro, de graça e sem chave (fonte: Alternative.me):
```bash
uv run ci data medo-ganancia
```

Dinheiro em stablecoins (moedas digitais presas ao dólar, como USDT e USDC), dia a dia, de graça e sem chave (fonte: DefiLlama). Quando esse total cresce, entra dinheiro novo no mercado cripto; quando cai, dinheiro está saindo:
```bash
uv run ci data stablecoins
```

Dados da blockchain do BTC e do ETH, dia a dia (fonte: Coin Metrics, plano gratuito): quantos endereços usaram a rede, quantas transações, quanto de moeda entrou e saiu das corretoras e o MVRV (valor de mercado dividido pelo preço médio pago por quem tem a moeda; abaixo de 1, em média os donos estão no prejuízo). A licença é só para uso não comercial:
```bash
uv run ci data blockchain
```

Com esses três baixados, o estado do mercado (`ci research scores`, relatório diário e painel) ganha quatro notas novas, de -100 a +100 comparando com o passado: **Humor** (+ = mais ganância que o normal), **Stablecoins** (+ = mais dinheiro novo entrando), **MVRV** (+ = preço caro em relação ao que os donos pagaram) e **Fluxo às corretoras** (+ = mais moedas indo para as corretoras, muitas vezes para serem vendidas). Sem os dados, aparece "n/d":
```bash
uv run ci research scores --symbols BTCUSDT,ETHUSDT
```

O primeiro comando baixa os candles do arquivo gratuito da Binance, confere a "impressão digital" (checksum) de cada arquivo e guarda tudo na pasta `data/` (que nunca vai para o GitHub). Rodar de novo não baixa nada repetido.

### Universo de ativos (quais moedas o sistema acompanha)
```bash
uv run ci universe build --start 2023-01 --end 2026-12
uv run ci universe show
uv run ci universe show --month 2024-06
uv run ci universe show --exclusions
uv run ci universe renames
uv run ci universe check
uv run ci universe bars --interval 1h
```
Relatório de qualidade dos dados:
```bash
uv run ci data quality --interval 1h
```
Mostra um resumo na tela e grava o relatório completo em `data/reports/quality/`.

Preços ao vivo (só dados públicos, sem chave e sem ordens):
```bash
uv run ci live record --interval 1m --minutes 3
```
Fica conectado à Binance pelo tempo pedido e grava cada candle que fecha. Antes de conectar, confere os últimos 3 dias e busca na API qualquer candle que esteja faltando. Com `--minutes 0` roda sem parar; para encerrar, aperte Ctrl+C (o que já chegou fica gravado).

Dados que a Binance só guarda por pouco tempo (livro de ofertas e dados de futuros):
```bash
uv run ci live snapshots --minutes 10   # grava por 10 minutos
uv run ci live status --horas 1         # confere se a última hora está completa
uv run ci live status --horas 72 --desde 2026-12-11T15:00   # confere a partir de um horário (UTC)
```
A cada minuto grava as 20 melhores ofertas de compra e de venda de cada moeda do universo e o preço dos contratos futuros (a diferença para o preço à vista se chama *basis*). A cada 5 minutos grava os contratos em aberto, as compras e vendas agressivas e quantas contas estão compradas ou vendidas nos futuros. Uma vez por dia guarda as regras dos pares. Só lê dados públicos: sem chave e sem ordens. O `status` compara as linhas gravadas com as esperadas e diz "ok" se faltar menos de 1%.
O gravador salva no disco a cada 15 minutos, então o `status` só confere até o último salvamento e avisa até que horas os dados estão salvos. Se faltarem períodos de futuros (a Binance às vezes publica com atraso), este comando busca o que faltou; a Binance guarda esses dados por 30 dias:
```bash
uv run ci live backfill --horas 72
```
Os arquivos brutos da gravação ocupam bastante espaço (cerca de 1,3 GB a cada 3 dias). Para compactar os dias que já terminaram, num arquivo `.tar.gz` por dia (como um .zip), use:
```bash
uv run ci live compact
```
Antes de apagar cada arquivo solto, o comando confere que a cópia compactada está idêntica. Nada se perde: o dia inteiro volta com `tar -xzf`.

O `bars` baixa candles de 1h de todas as moedas que já fizeram parte do universo (cerca de 190 MB, de 5 a 15 minutos na primeira vez).
O `check` consulta a Binance **ao vivo** (só dados públicos, sem chave e sem ordens): lê as regras de cada par e o livro de ofertas das moedas do universo, e mostra quais passam nos filtros de spread e profundidade.
O `build` lista todos os pares em USDT que já existiram na Binance (inclusive os que saíram), baixa os candles diários de cada um e escolhe, mês a mês, até 15 ativos. **Na primeira vez leva de 20 a 40 minutos** e ocupa uns 350 MB; depois só baixa o que falta. Se aparecer `ERRO: ... O universo NÃO foi salvo`, rode de novo; se repetir, me mande a mensagem.

Simulador (backtest), primeira peça:
```bash
uv run ci backtest replay
```
Passa os candles de 1h de BTC e ETH (2023-01 a 2026-11) pelo relógio do simulador, duas vezes. Deve terminar com "Entregues antes da hora: 0" e "Rodadas idênticas: sim". Leva menos de um minuto.

Contabilidade, exemplo simples:
```bash
uv run ci backtest ledger-demo
```
Compra BTC com 1.000 USDT no primeiro dia de 2023-01 e vende no último dia de 2026-11, pagando 0,1% de taxa em cada operação. Mostra caixa final, taxas e resultado; deve terminar com "Contas fecham ...: sim".

Simulador de ponta a ponta (compra no início, vende no fim, sem estratégia):
```bash
uv run ci backtest sim-demo
```
Deve mostrar a compra decidida no fechamento de um candle e executada no candle seguinte, e terminar com "Execuções no próprio candle da decisão: 0" e "Duas rodadas idênticas e contas fecham: sim". Precisa das regras dos pares guardadas (`ci universe check`).

Tamanho de posição pelo risco:
```bash
uv run ci backtest size --symbol BTCUSDT --equity 700 --stop-pct 5
```
Com o último preço guardado, mostra quanto comprar para que, se o stop for atingido, a perda seja 0,25% do capital da subcarteira.

Métricas de desempenho (exemplo: comprar BTC no início e vender no fim):
```bash
uv run ci backtest metrics --symbol BTCUSDT --start 2023-01 --end 2026-11
```
Mostra retorno, risco (quedas, volatilidade, VaR), números por trade e uma tabela de retorno por mês. No fim há uma conferência feita direto dos preços, sem o simulador, para você comparar. Também grava um relatório em HTML; o caminho aparece no fim da saída. Para abrir no navegador, rode no terminal `explorer.exe data/reports/backtests` e dê dois cliques no arquivo `.html` mais recente.

Benchmarks (as referências que toda estratégia precisa superar):
```bash
uv run ci backtest benchmarks --start 2023-01 --end 2026-11
```
Compara três jeitos simples de investir: comprar BTC e segurar, aportar todo mês em BTC (DCA) e manter metade em BTC e metade em ETH, reequilibrando todo mês. Uma estratégia só vale a pena se, depois dos custos, for melhor que esses três.

Teste anti-vazamento (o simulador não "espia" o futuro):
```bash
uv run ci backtest leakage
```
Troca os preços depois de alguns pontos de corte por preços inventados e confere que nada do que foi decidido antes de cada corte mudou. Deve terminar com "Nenhum vazamento".

Estratégia M1 (seguir tendência) com dados reais:
```bash
uv run ci backtest strategy --strategy m1 --symbols BTCUSDT,ETHUSDT --start 2023-01 --end 2026-11
```
Precisa das velas diárias (1d) de BTC e ETH baixadas (`uv run ci data download BTCUSDT --interval 1d --start 2022-06 --end 2026-11` e o mesmo para ETHUSDT; começar antes de 2023 dá os 120 dias de aquecimento). Mostra os mesmos números do `ci backtest metrics`, quanto tempo a estratégia ficou comprada e uma comparação com os três benchmarks. Para testar só a M1 no anti-vazamento: `uv run ci backtest leakage --cases m1`.

Estratégia C1 (rompimento de volatilidade, velas de 4 horas): baixe antes as velas de 4h (`uv run ci data download BTCUSDT --interval 4h --start 2022-12 --end 2026-11` e o mesmo para ETHUSDT) e rode `uv run ci backtest strategy --strategy c1`.

Estratégia L2 (DCA inteligente): `uv run ci backtest l2`. Precisa das velas diárias do BTC desde 7 meses antes do início (para a média de 200 dias). Mostra, mês a mês, quanto comprou e por quê, e compara com o DCA comum aportando o mesmo dinheiro.

Estratégia L1 (parte de longo prazo: 17,5% em BTC, 17,5% em ETH, o resto em USDT, com bandas): `uv run ci backtest l1`. Precisa das velas diárias de BTC e ETH desde 2020. Mostra, para o período inteiro e para a metade final, a L1 ao lado dos mesmos pesos ajustados todo mês, de comprar e segurar BTC e do 50/50, e diz se ela passou nos critérios escritos na ficha antes do teste. **Rebalancear** é vender um pouco do que subiu e comprar do que caiu para voltar às fatias combinadas; **banda** é a folga permitida antes de mexer (aqui, entre 15% e 20% por moeda).

Simular outro risco por operação (só simulação, não muda o `configs/base.yaml`): acrescente `--risco-por-operacao 1` (para 1%). Cada valor testado conta como uma nova tentativa no registro de experimentos, de propósito: testar muitas variações e escolher a melhor aumenta a chance de enganar a si mesmo.

Triagem rápida (testar variações em segundos):
```bash
uv run ci research screen
```
Primeiro confere que a triagem dá exatamente os mesmos sinais que o simulador ("todos idênticos"). Depois mostra uma linha por variação das janelas da M1. Os números são aproximados (sem o tamanho por risco) e servem para comparar variações entre si. Cada variação conta como tentativa no registro.

Validação (o resultado é estratégia de verdade ou sorte?):
```bash
uv run ci research validate
```
Mostra quatro medidas para a M1: o Sharpe corrigido pelo número de tentativas (precisa passar de 95%), a probabilidade de sobreajuste (quanto menor, melhor), o walk-forward (escolher pelo passado e testar no futuro) e um Monte Carlo com 2.000 histórias alternativas (a faixa de resultados possíveis). Não muda nada e não conta como tentativa.

Para a C1 (rompimento de volatilidade), a mesma validação:
```bash
uv run ci research validate --strategy c1
```
Roda 27 variações da C1 no simulador completo, por isso demora cerca de 1 minuto (a M1 leva segundos).

Indicadores de mercado de um dia:
```bash
uv run ci research features --date 2026-11-30
```
Mostra tendência, volatilidade e fluxo de BTC e ETH naquele dia, calculados só com dados até ele. Sem `--date`, usa o último dia guardado.

Notas de -100 a +100 por dimensão (tendência, volatilidade, pressão compradora):
```bash
uv run ci research scores --date 2026-11-30 --historico 5
```
Cada nota compara o dia com até 4 anos anteriores do mesmo ativo, sem olhar o futuro. Mostra também os indicadores que mais pesaram e, com `--historico N`, as notas dos N dias anteriores.

Retrato do mercado de um dia (e gravação de vários dias):
```bash
uv run ci research snapshot --date 2026-11-30
uv run ci research snapshot --date 2026-11-01 --ate 2026-11-30 --salvar
```
O primeiro mostra as notas de cada ativo e do mercado, um texto explicando cada ativo em português e a impressão digital (SHA-256) do retrato. O segundo grava um arquivo por dia em `data/intelligence/snapshots/v4/1d/`. Rodar de novo não sobrescreve nada: confere se o retrato refeito é idêntico ao gravado e avisa se for diferente.

Painel no navegador (só no seu computador, com senha). No terminal do Ubuntu:
```bash
export CI_UI_PASSWORD='escolha-uma-senha'
uv run ci ui
```
Depois abra http://127.0.0.1:8501 no navegador do Windows (Chrome, Edge…) e digite a senha. A senha vale só para aquele terminal: ao fechar o terminal, é preciso rodar o `export` de novo. Ao recarregar a página (F5), o painel pede a senha outra vez; é normal. O painel só mostra dados; não envia ordens. Se a seção "Saúde dos dados" disser "atrasado", o próprio painel mostra os comandos de download para copiar; depois de rodar, clique em "Recarregar dados". Para fechar o painel, aperte Ctrl+C no terminal.

Relatório diário (resumo do mercado em português):
```bash
uv run ci report daily        # gera agora: baixa as velas novas e escreve o relatório
uv run ci scheduler           # deixa rodando: gera sozinho todo dia às 08:00 (Brasília)
```
O relatório fica em `data/reports/daily/AAAA-MM-DD.md` (abre em qualquer editor de texto; no VS Code, Ctrl+Shift+V mostra formatado). O agendador só funciona enquanto aquele terminal do Ubuntu estiver aberto e o PC ligado. Se o PC estiver dormindo às 08:00, ele gera ao acordar (até 1 hora depois). Se o PC estava desligado, basta abrir o terminal e rodar `uv run ci scheduler` de novo: passando das 08:00 sem o relatório do dia, ele gera na hora. Para parar, Ctrl+C. O título do relatório traz duas datas: o dia em que foi gerado e o último dia de mercado fechado (o de ontem).

Histórico das rotinas (cada vez que o relatório roda, sozinho ou pelo comando, fica anotado no banco de dados):
```bash
docker compose up -d postgres   # o banco precisa estar ligado
uv run ci jobs                  # últimas 10 execuções: quando, qual rotina, ok ou FALHOU, quanto tempo levou
```
Com o banco desligado, o relatório sai do mesmo jeito; só não fica anotado (aparece um aviso dizendo isso). Uma linha "FALHOU" traz o motivo no fim.

Regimes de mercado (o "clima" de cada dia) e como eles se sucedem:
```bash
uv run ci research regimes --salvar
```
Mostra o regime atual de BTC e ETH, quanto tempo cada regime costuma durar, a chance de continuar no dia seguinte, para onde o mercado vai quando muda e as últimas mudanças. Com `--salvar`, grava a tabela de regimes por data em `data/research/regimes/` (abre no Excel).

Registro de experimentos:
```bash
uv run ci research registry
```
Lista todos os testes já feitos (inclusive os que falharam) e confere se ninguém apagou ou alterou alguma linha. No fim mostra quantas tentativas diferentes cada estratégia já teve.

Modelo de custos:
```bash
uv run ci backtest costs
```
Mostra as taxas em uso, um exemplo de custo/risco e compara o custo estimado com o custo real de comprar nos livros de ofertas guardados pelo `ci universe check`. O relatório completo vai para `data/reports/costs/`.

### Alertas no Telegram e conta de teste da Binance

O arquivo `.env` (na pasta do projeto, dentro do Ubuntu: `\\wsl.localhost\Ubuntu\home\Fellipe_LS\crypto-intel`) guarda as senhas do robô. Ele nunca vai para o GitHub. Para editar, abra com o Bloco de Notas e **só acrescente** linhas no final.

```bash
uv run ci testnet check     # confere a chave da testnet (Binance de mentira) e mostra o saldo de teste
uv run ci telegram setup    # descobre o seu chat com o bot e guarda TELEGRAM_CHAT_ID no .env
uv run ci telegram test     # manda uma mensagem de teste para o seu Telegram
uv run ci testnet ordem-teste --valor 20   # compra e vende 20 USDT de BTC na testnet (dinheiro de mentira); precisa do Docker aberto
uv run ci testnet ordens    # últimas ordens gravadas no banco de dados
uv run ci testnet conferir  # compara as ordens do robô com as da Binance de teste (só mostra)
uv run ci paper status      # robô de treino: dias rodando, patrimônio, posições (docs/runbooks/paper.md)
uv run ci paper resumo --enviar   # manda agora para o Telegram o resumo diário do treino (chega sozinho às 21h05)
uv run ci paper relatorio   # relatório do treino inteiro: dias, falhas, paradas e resultado de cada estratégia
uv run ci fiscal pessoal --mes 2026-12 --valor 1234,56   # anota as SUAS vendas do mês (o robô não vê a sua conta)
uv run ci fiscal vendas     # vendas do mês (robô + suas) contra o teto de R$ 35 mil; só avisa, nunca bloqueia
| F4.09b Monitor de vendas do mês em BRL | ✅ (2026-12-15) | `risk/monthly_sales.py` + `ci fiscal vendas/pessoal`: soma as vendas do mês no calendário de Brasília (robô em dinheiro real, convertido pela cotação USDT/BRL da hora, mais as vendas pessoais anotadas pelo Fellipe) e compara com o teto de R$ 35 mil; avisos em 70% e 90%, uma vez por mês cada (registro em `data/fiscal/sales_alerts.json`), com `--avisar` no Telegram; **nunca bloqueia** (DECISIONS_LOG #3/#15, contagem conservadora: troca por USDT conta como venda). Sem cotação, falha fechado (não chuta). O robô ainda não tem modo real, então conta R$ 0; `--treino` mostra as vendas do treino em reais, sem contar para o imposto |
uv run ci paper faixas      # calcula as faixas do monitor de desvio (pausa a estratégia que foge do backtest)
uv run ci paper retomar t1  # tira a pausa do monitor de desvio de uma estratégia
uv run ci testnet relogio   # confere se o relógio do PC está certo
```
A `ordem-teste` passa pelo mesmo caminho que o robô vai usar: botão de emergência, controle de risco, registro das ordens (`data/testnet/orders.json`) e a corretora. Se o botão de emergência estiver acionado, a compra é vetada, e esse é o comportamento certo.
Antes do `setup`, mande um "oi" para o seu bot no Telegram: é assim que o robô descobre para quem escrever. O token do bot é uma senha; nunca é mostrado na tela.

## Parte 3 — Glossário rápido

| Termo | Explicação curta |
|---|---|
| Terminal | Janela onde você digita comandos. Ctrl+C cancela; para copiar use Ctrl+Shift+C, para colar Ctrl+Shift+V ou botão direito. |
| Repositório (repo) | A pasta do projeto com todo o histórico de mudanças. |
| Commit | Uma "foto" das mudanças, com uma mensagem dizendo o que mudou. |
| Branch | Uma linha paralela de trabalho; `main` é a principal. |
| Pull request (PR) | Um pedido para juntar mudanças na `main`, onde dá para revisar antes. |
| CI (GitHub Actions) | Um robô que roda os testes no GitHub a cada mudança. Verde = tudo passou. |
| Teste automático | Um pequeno programa que confere se outro pedaço do código faz o que deveria. |
| Configuração (`configs/base.yaml`) | Os parâmetros do projeto (capital, limites de risco etc.). Mudar limites de risco exige a sua aprovação registrada. |
| ADR | Documento curto que registra uma decisão técnica e o porquê. |
| Backtest | Simular uma estratégia no passado, com custos, para ver como teria se saído. |
| Paper trading | Operar com dados reais, mas dinheiro de mentira. |
| Drawdown | Quanto o patrimônio caiu desde o maior valor já atingido. |
| Teste de estresse | Conta de "e se": quanto a carteira perderia agora num dia muito ruim (ex.: BTC caindo 30%). Não é previsão. |
| Monitor de desvio | Vigia se a estratégia se comporta muito diferente do que o backtest mostrou (queda, perdas seguidas, número de operações). Se sim, pausa ela: nada novo é aberto até você liberar. |
| Candle (barra) | Resumo do preço num intervalo: abertura, máxima, mínima, fechamento e volume. Um candle de 1h resume uma hora. |
| Checksum | "Impressão digital" de um arquivo. Se um byte mudar, ela muda; serve para garantir que o download veio inteiro e correto. |
| Lacuna (gap) | Período em que falta candle, por exemplo quando a exchange parou. |
| Funding | Taxa paga periodicamente (a cada 8h no BTC) entre quem está comprado e quem está vendido nos contratos perpétuos. Funding alto e positivo indica muita gente apostando na alta com alavancagem. |
| Open interest (OI) | Total de contratos futuros em aberto. OI subindo rápido indica mais alavancagem no mercado. |
| Kill switch (botão de emergência) | Comando que para o robô na hora, em níveis: bloquear ordens novas, cancelar as abertas, vender o curto prazo. Só volta ao normal com reset manual. Ver `docs/runbooks/kill_switch.md`. |
| Drill | Ensaio com situação inventada para provar que um mecanismo de emergência funciona, como um simulado de incêndio. |
| Veto | Quando o controle de risco recusa uma ordem. Ele sempre diz o motivo. |
| Dedo gordo (fat-finger) | Ordem grande demais por erro (de digitação ou de programa). O controle de risco recusa em vez de diminuir, porque é sinal de defeito. |
| Depeg | Quando uma stablecoin (como o USDT) deixa de valer 1 dólar. |
| Preço médio contra a posição | Comprar mais de um ativo que está caindo para "baixar o preço médio". Proibido, exceto no DCA de longo prazo, que é feito para isso. |
| PIN | Senha só de números. O robô guarda só um código derivado dele (hash), nunca o PIN em si. |
| Universo | A lista de ativos que o sistema pode negociar num certo mês (até 15). É refeita todo dia 1º, usando só dados que já existiam naquele momento. |
| Volume diário mediano (ADV) | Quanto dinheiro (em USDT) o ativo negocia num dia típico. Usamos a mediana dos últimos 30 dias, que ignora dias de pico isolados. Ativo com pouco volume custa mais caro para comprar e vender. |
| Troca de nome (migração) | Quando um token vira outro, como MATIC→POL. O sistema junta o histórico dos dois para a "idade" do ativo não recomeçar do zero. Cada troca é conferida com os preços: o novo abre exatamente onde o antigo fechou. |
| Spread | Diferença entre o melhor preço de compra e o melhor de venda. É um custo pago a cada operação, além da taxa. |
| bps (ponto-base) | 1 bps = 0,01%. Um spread de 10 bps é 0,10% do preço. |
| Profundidade (±1%) | Quanto dinheiro está esperando no livro de ofertas até 1% acima ou abaixo do preço atual. Livro raso faz uma ordem maior "andar" o preço contra você. |
| Regras do par (exchangeInfo) | Limites da Binance para cada par: passo de preço, tamanho mínimo e passo da quantidade e valor mínimo da ordem (ex.: 5 USDT no BTCUSDT). Ordem fora das regras é recusada. |
| Bad tick | Um preço errado ou absurdo num candle, que volta ao normal logo em seguida. Pode ser erro de dado ou manipulação (pump-and-dump). |
| Pump-and-dump | Alguém infla o preço de uma moeda de repente e vende no topo; o preço despenca logo depois. |
| Wash trading | Volume falso: a mesma pessoa compra e vende para si mesma, para parecer que a moeda é muito negociada. |
| Deslistado | Par que a Binance parou de negociar. Continua no histórico de propósito. |
| Viés de sobrevivência | Erro de testar uma estratégia só com as moedas que existem hoje: as que quebraram somem do teste e o resultado parece melhor do que seria. Por isso guardamos os deslistados. |
| Point-in-time | Cada decisão usa só o que já era conhecido naquele instante. Evita "espiar o futuro" no backtest. |
| WebSocket | Uma conexão que fica aberta: a Binance "empurra" os preços assim que mudam, em vez de o sistema ficar perguntando toda hora. A Binance derruba cada conexão depois de 24 h; o sistema reconecta sozinho. |
| Reparo de buracos | Se a conexão cair, alguns candles podem não chegar. Antes de reconectar, o sistema confere o que falta e busca esses candles pela API normal. |
| Evento | Cada "mensagem" que circula no sistema: um candle que fechou, um sinal de uma estratégia, uma ordem, uma execução. Cada uma diz quando aconteceu e a partir de quando podia ser conhecida. |
| Determinístico | Rodar duas vezes com os mesmos dados dá exatamente o mesmo resultado. Sem isso não dá para confiar em comparação entre estratégias. |
| Impressão digital (hash) | Um código curto calculado a partir de uma sequência inteira; se um único evento mudar de lugar, o código muda. |
| Custo médio | Quanto, em média, você pagou por cada unidade que ainda tem, já somando as taxas da compra. O lucro de uma venda é o preço de venda menos esse custo. |
| Realizado / não realizado | Realizado é o lucro (ou prejuízo) de vendas já feitas. Não realizado é o que você ganharia ou perderia se vendesse agora o que ainda tem. |
| Slippage | Quanto o preço anda contra você enquanto a sua ordem é executada. Ordem pequena num livro fundo quase não tem; ordem grande num livro raso tem bastante. |
| Custo/risco | Quanto a operação custa (ida e volta) dividido por quanto você perderia se o stop fosse atingido. Acima de 0,20 a operação é recusada: os custos comeriam a vantagem. |
| CAGR | Retorno médio por ano, já com juros compostos. 21% em 2 anos dá CAGR de 10%. |
| TWR | Retorno ponderado pelo tempo: tira o efeito de aportes e saques. Se você aporta 100 e o patrimônio sobe 100, o TWR é zero. |
| XIRR | Retorno ponderado pelo dinheiro: leva em conta quando e quanto você aportou. Sem aportes no meio, fica igual ao CAGR. |
| Volatilidade | O quanto o retorno oscila de um dia para o outro, expresso ao ano. Maior = mais sobe e desce. |
| Sharpe | Retorno médio dividido pela volatilidade (ao ano). Mede retorno por unidade de oscilação; acima de 1 é bom, comparado sempre com os benchmarks. |
| Sortino | Como o Sharpe, mas só conta as oscilações para baixo (as que doem). |
| Calmar | CAGR dividido pela queda máxima. Quanto se ganha por ano para cada 1% de queda máxima. |
| Ulcer Index | Mede quão fundas e quão longas foram as quedas, juntas. Menor = menos sofrimento. |
| VaR / CVaR | VaR 95%: a perda diária que só é superada em 5% dos dias. CVaR 95%: a perda média nesses 5% piores dias. |
| Assimetria / curtose | Formato da distribuição dos retornos. Assimetria negativa = quedas raras e grandes; curtose alta = dias extremos mais frequentes que o normal. |
| Tail ratio | Tamanho dos bons dias extremos dividido pelo dos maus dias extremos. Acima de 1 é favorável. |
| Exposição | Fração do tempo com posição aberta. |
| Taxa de acerto / payoff | Taxa de acerto: % de trades com lucro. Payoff: ganho médio dividido pela perda média. Uma estratégia pode acertar pouco e ganhar se o payoff for alto. |
| Profit factor | Soma dos ganhos dividida pela soma das perdas. Acima de 1 = lucrou no total. |
| Expectativa / R | Resultado médio por trade. Em R: em múltiplos do valor arriscado até o stop (1 R = o que você perde se o stop for atingido). |
| Giro (turnover) | Quantas vezes o patrimônio foi comprado e vendido por ano. Mais giro = mais custo. |
| Beta / correlação | Beta: quanto a estratégia costuma se mover quando o BTC move 1%. Correlação: o quanto andam juntos (1 = sempre juntos, 0 = sem relação). |
| Registro de experimentos / tentativas | Caderno que anota todo teste feito, inclusive os ruins. Quanto mais tentativas, mais fácil achar um bom resultado por sorte; por isso o número de tentativas entra na correção estatística (Deflated Sharpe). |
| Benchmark | Uma referência simples para comparar. Se uma estratégia complicada não ganha de "comprar BTC e esquecer", não vale o risco nem o trabalho. |
| Vazamento (look-ahead) | Quando uma simulação usa, sem querer, uma informação que só existiria depois (ex.: o preço de fechamento do dia para decidir no meio do dia). Faz o resultado parecer ótimo no teste e falhar na vida real. |
| Seguir tendência | Comprar o que vem subindo e sair quando a subida acaba. Ganha nas grandes altas e perde um pouco em mercados que andam de lado. |
| ATR | "Average True Range": o tamanho médio do movimento de um dia. Serve para pôr a saída de proteção a uma distância proporcional à agitação do mercado. |
| Whipsaw (serrote) | Quando o preço sobe e desce sem direção e a estratégia compra e vende várias vezes seguidas, perdendo um pouco (e pagando custo) em cada vez. É o principal risco de seguir tendência. |
| Triagem (screening) | Um teste simplificado e muito rápido para descartar ideias ruins antes de gastar tempo com o teste completo. |
| Paridade | Conferir que dois jeitos de calcular a mesma coisa dão exatamente o mesmo resultado. Aqui: a triagem e o simulador têm de gerar os mesmos sinais. |
| Sobreajuste (overfitting) | Quando uma estratégia foi ajustada tanto ao passado que "decorou" o ruído; vai bem no teste e mal na vida real. |
| Walk-forward | Escolher os parâmetros só com dados do passado e medir o resultado no período seguinte, que a escolha não viu; repete andando no tempo. |
| Deflated Sharpe | O Sharpe corrigido pelo número de tentativas feitas: quanto mais variações testadas, mais alto o Sharpe precisa ser para não ser sorte. |
| PBO | Probabilidade de sobreajuste: em quantas divisões do período a melhor variação da primeira metade foi mal na segunda. |
| Monte Carlo em blocos | Embaralhar pedaços do histórico de retornos para criar milhares de "histórias alternativas" e ver a faixa de resultados que a mesma estratégia poderia ter tido. |
| Rompimento (breakout) | Quando o preço passa da máxima recente. A C1 só compra rompimentos que vêm depois de um período calmo e com volume alto. |
| Bandas de Bollinger / compressão | Faixa em volta da média que se alarga quando o preço oscila muito e se estreita quando fica calmo. Bandas estreitas = compressão. |
| Compras a mercado (taker) / CVD | Quem compra "a mercado" aceita o preço do momento, mostrando pressa. Quando a maior parte do volume é desse tipo de compra, há pressão compradora. O CVD acumula essa diferença entre compras e vendas a mercado. |
| Mayer Multiple | Preço do BTC dividido pela média dos últimos 200 dias. Abaixo de 1 = mais barato que a média; acima de 2,4 historicamente marcou euforia. |
| ADX | Mede a força de uma tendência, sem dizer se é de alta ou de baixa. Abaixo de 20 = mercado sem direção; acima de 25 = tendência forte. |
| Volatilidade Parkinson / Garman-Klass | Jeitos de medir a agitação do preço usando também a máxima e a mínima do dia (e a abertura), não só o fechamento. Costumam ser mais precisos com poucos dados. |
| Percentil | Posição de um valor numa lista ordenada. "Percentil 90" = maior que 90% dos valores comparados. As notas do sistema usam percentis calculados só com os dias anteriores. |
| Nota por dimensão (score) | Resumo de -100 a +100 de um aspecto do mercado (tendência, volatilidade, pressão compradora), comparando hoje com o próprio passado do ativo. 0 = normal; perto de +100 ou -100 = extremo. Não é previsão: descreve o momento. |
| Retrato do mercado (snapshot) | Arquivo com tudo o que o sistema sabia do mercado num dia: indicadores e notas de cada ativo e a média do mercado. Refeito para uma data passada, sai idêntico byte a byte; se sair diferente, os dados ou o método mudaram. |
| Regime de mercado | Rótulo simples para o "clima" do mercado num período: alta calma, alta agitada, lateral, baixa, capitulação (queda violenta) ou euforia (alta esticada e rápida). Serve para cada estratégia dizer em que clima pode operar. |
| Matriz de transição | Tabela que mostra, para cada regime, com que frequência o mercado continua nele no dia seguinte ou passa para outro. |
| Painel (dashboard) | Página no navegador que junta as informações do sistema em gráficos e tabelas. O nosso roda só no seu computador (endereço 127.0.0.1, que ninguém de fora acessa). |
| Agendador | Programa que fica rodando e executa tarefas em horários marcados, como o relatório das 08:00. |
| Livro de ofertas | Lista das ordens de compra e de venda esperando na corretora, com preço e quantidade. Mostra quanto dá para comprar ou vender sem mexer muito no preço. |
| Basis | Diferença entre o preço do contrato futuro e o preço à vista da moeda. Basis alto indica muita gente apostando na alta com alavancagem. |
| Contratos em aberto (open interest) | Quantos contratos futuros estão abertos no momento. Subir junto com o preço indica dinheiro novo entrando na aposta. |
| Banco de dados (Postgres) | Programa que guarda informações em tabelas, como uma planilha que o sistema consulta. Aqui ele anota cada execução das rotinas automáticas (tabela `job_runs`). Roda dentro do Docker. |
| DCA | Aportar um valor fixo em datas fixas (ex.: todo mês), sem tentar acertar o melhor momento. |
| Rebalancear | Voltar a carteira para as proporções combinadas (ex.: 50/50), vendendo o que subiu demais e comprando o que ficou para trás. |
| Ordem a mercado / limitada | A mercado executa na hora, pelo melhor preço disponível (paga spread e slippage). Limitada fica esperando no livro até alguém aceitar o seu preço; pode nunca executar. |
| Tick | O menor passo de preço permitido no par (no BTCUSDT, 0,01 USDT). |
| Stop | Preço abaixo da compra em que a operação é encerrada para limitar a perda. O tamanho da posição é calculado a partir dele. |
| Sleeve | Uma "subcarteira" com capital, limites e resultado próprios (longo, médio, curto). |

---

## Parte 4 — Quando algo der errado

1. Copie **a mensagem de erro inteira** (no terminal do Ubuntu, selecione com o mouse e use Ctrl+Shift+C).
2. Me envie dizendo qual comando você rodou.
3. Não apague pastas nem arquivos tentando consertar: quase tudo se resolve sem isso.
