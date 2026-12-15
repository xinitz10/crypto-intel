# Runbook: robô de treino (paper, F4.11)

O robô de treino opera **com dinheiro de mentira**, usando os preços **reais** da Binance. Nenhuma ordem vai para corretora nenhuma: as compras e vendas são simuladas com as mesmas regras do backtest (preço de abertura da vela seguinte, metade do spread, slippage e taxa).

Por que não usamos a testnet nas ordens? Os preços da testnet não acompanham o mercado real. Um sinal calculado com o preço real seria executado lá a um preço sem relação nenhuma, e o resultado do treino não valeria nada. A testnet continua servindo para testar o caminho das ordens (`ci testnet ordem-teste`).

## Como funciona
- A cada hora, aos 5 minutos, o robô baixa as velas que fecharam e roda as estratégias **desde o início do treino**, com os dados que já chegaram. O mesmo código do backtest faz tudo: sinal, tamanho, risco, ordem, execução simulada e livro-caixa.
- Como tudo é recalculado do início, desligar o PC não perde nada. Ao religar, ele recalcula e chega exatamente no mesmo ponto (decisão nº 17).
- As ordens ficam gravadas no banco de dados (tabelas `paper_orders` e `paper_order_events`) e em `data/paper/orders.json`. Se o recálculo não bater com o que já foi gravado, isso é uma **divergência**: o botão de emergência sobe para o nível 2 e o robô para de abrir posições.
- O botão de emergência vale no treino. Enquanto ele estiver acionado, o controle de risco recusa compras novas, exatamente como faria com dinheiro de verdade.

| Estratégia | Velas | Pares | Capital simulado |
|---|---|---|---|
| M1 (seguir tendência) | 1 dia | BTC e ETH | 4.000 USDT |
| C1 (rompimento de volatilidade) | 4 horas | BTC e ETH | 4.000 USDT |
| T1 (exercitador do sistema) | 1 hora | BTC e ETH | 2.000 USDT |

M1 e C1 não passaram na validação estatística (Fase 2). O treino serve para provar que o **sistema** roda 2 semanas sem falha grave, e não para aprovar as estratégias.

**T1 não é uma estratégia de investimento.** Ela entrou em 15/12, a pedido do Fellipe, para o sistema ser testado com mais frequência: M1 e C1 operam pouco, e o caminho das ordens (tamanho, risco, ordem, execução, registro e conferência) poderia passar duas semanas sem uso. T1 compra quando o fechamento de 1 hora fica acima da média das últimas 12 horas e vende quando fica abaixo (ou no stop de 2 ATR, a variação média recente), com o mesmo risco de 0,25% por operação. Opera várias vezes por semana. Nunca foi validada e só roda com dinheiro de mentira; sai do treino depois que o sistema estiver provado. Ordens de estratégias diferentes são separadas pelo nome da estratégia no código da ordem, então duas estratégias no mesmo bolso (sleeve) não se confundem.

## Regras do treino (o que é testado e como saber se deu certo)

**Premissas**
- Dinheiro de mentira: 4.000 USDT para M1 (tendência, velas de 1 dia), 4.000 USDT para C1 (rompimento, velas de 4 horas) e 2.000 USDT para T1 (exercitador, velas de 1 hora), só em BTC e ETH.
- Preços reais da Binance; compra e venda simuladas: preço de abertura da vela seguinte, mais metade do spread (diferença entre o preço de compra e o de venda), escorregão no preço e taxa da Binance.
- O treino testa o **sistema**, não as estratégias. M1 e C1 não passaram na validação com preços antigos (Fase 2); lucro ou prejuízo aqui não aprova nem reprova nada.

**O que é medido**
1. Continuidade: uma rodada por hora, sem buracos longos (o relatório lista paradas de mais de 75 min).
2. Integridade: as ordens e execuções registradas batem, uma a uma, com o recálculo. Diferença = **falha grave**.
3. Dados: velas no prazo e falhas da Binance contadas.
4. Segurança: o botão de emergência sobe quando deve (dados atrasados, erros seguidos, falha grave) e não sem motivo.
5. Recuperação: volta sozinho depois de desligar (testado de verdade em 15/12, queda de luz).
6. Avisos: o resumo chega no Telegram todo dia às 21h05.

**Critério**
- **Aprovado:** 14 dias contados, 14 dias completos desde o início e zero falhas graves.
- **Reprovado:** qualquer falha grave. A causa é corrigida e a contagem volta ao dia 1.
- **Sinais de alerta:** ⚠️ no resumo diário, botão de emergência acima do nível 0, "Falhas graves" acima de 0 no relatório.
- O resumo diário traz a linha "Critério: N de 14 dias contados; falhas graves desde o início: N; 14 dias completos em ...".

**Frequência:** M1 e C1 só operam quando aparece um sinal e podem passar dias paradas. Por isso existe T1, que opera várias vezes por semana e mantém o caminho das ordens e a conferência de hora em hora sempre em uso. O relatório final mostra quantas ordens e execuções simuladas houve.

## Comandos (no Ubuntu, dentro da pasta do projeto)
```bash
uv run ci paper iniciar     # uma vez só: marca o início (os 14 dias contam a partir daqui)
uv run ci paper rodada      # uma rodada agora, para conferir
uv run ci paper status      # como está: dias rodando, patrimônio, posições, problemas
uv run ci paper resumo      # o resumo do dia (o mesmo do Telegram); --enviar manda agora
uv run ci paper relatorio   # relatório do treino inteiro; --salvar grava em data/paper/relatorio.md
```

### Resumo diário no Telegram
Todo dia, na primeira rodada depois da meia-noite em UTC (21h05 em Brasília), o robô manda um resumo: dias contados (N de 14), rodadas do dia que fechou (quantas ok e quantas com problema; cada rodada entra em um resumo só), patrimônio e posições de cada estratégia, nível do botão de emergência e problemas da última rodada. Vai um resumo por dia, mesmo que o robô reinicie. O primeiro dia do treino só marca o início, então o primeiro resumo chega no dia seguinte. Se o Telegram falhar, o robô segue e tenta de novo na rodada seguinte. Com o PC desligado às 21h, o resumo chega na primeira rodada quando ele voltar.

### Deixar rodando sozinho (volta quando o PC religa)
Com o Docker Desktop aberto:
```bash
docker compose --profile paper up -d --build
docker compose logs -f paper        # ver as rodadas (Ctrl+C sai do log, o robô continua)
docker compose --profile paper stop paper   # parar
```
O serviço `paper` está com `restart: unless-stopped`. Quando o PC religa e o Docker Desktop abre sozinho, o robô volta, recalcula do início e segue.

### Relatório final
Cada rodada acrescenta uma linha em `data/paper/history.jsonl` (o arquivo só cresce). `ci paper relatorio` lê esse histórico e mostra: dias contados, rodadas ok e com problema, falhas graves (o registro não bateu com o recálculo), problemas de dados, o nível mais alto do botão de emergência, os períodos sem rodada (robô ou PC desligado), o resultado e a maior queda de cada estratégia e o veredito: 14 dias contados, 14 dias completos desde o início e nenhuma falha grave fecham o critério do treino. A contagem vira às 21h de Brasília (meia-noite no horário mundial, UTC) e o primeiro dia conta mesmo incompleto, então só os dias contados poderiam fechar com uns 12 dias e meio de verdade; por isso o relatório também exige os 14 dias completos (no treino atual: 29/12 às 07:00). O histórico começa na versão que o trouxe; rodadas anteriores não aparecem nele.

## Contagem dos 14 dias (decisão nº 17)
`ci paper status` mostra "Dias com o robô rodando sem problema: N de 14". Só entram os dias com pelo menos uma rodada sem problema. Os dias com o PC desligado não contam, mas também não zeram a contagem. Uma divergência é falha grave: a contagem volta ao dia 1 (`ci paper iniciar` num treino novo, depois de entender a causa).

## Quando algo dá errado
- **"dados atrasados"**: a vela não chegou até 10 minutos depois de fechar. Confira a internet. O botão sobe para o nível 1 e, depois de conferir, você volta com `uv run ci kill reset`.
- **"erros seguidos da exchange"**: 5 tentativas seguidas de baixar velas falharam. É a mesma coisa: internet ou Binance fora do ar.
- **divergência**: a cada rodada o robô confere se as ordens e execuções registradas (no banco e no arquivo) são exatamente as do recálculo, ordem por ordem, e se a posição em cada moeda bate (compras menos vendas, menos as taxas pagas na própria moeda). Qualquer diferença é divergência e leva o botão ao nível 2. Não resete sozinho. Me mande a saída de `uv run ci paper status`.
