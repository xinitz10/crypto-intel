# Strategy card — L2: DCA inteligente

- **Sleeve:** longo prazo
- **Versão:** 1 (2026-12-09)
- **Situação:** em pesquisa (backtest). Não aprovada para paper.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1).

## Hipótese
Aportar todo mês (DCA) já evita o erro de tentar acertar o momento. Aportar **mais quando o BTC está barato** em relação à sua média longa e **menos (ou nada) quando está caro**, realizando um pouco do lucro em zonas de euforia, deve dar um resultado melhor por dólar aportado (XIRR) que o DCA comum, com o mesmo dinheiro entrando na conta.

## Racional econômico
- O BTC passou por ciclos longos de euforia e capitulação; o preço se afasta muito da média de 200 dias nos extremos e volta para ela.
- Comprar mais nos períodos de medo e menos nos de euforia é a mesma ideia de rebalancear, aplicada ao aporte.

## Dados
- Candles diários do BTCUSDT (Binance spot). Período: 2023-01 a 2026-11; os 200 dias anteriores servem só para calcular a média.
- **Indicador de valuation da v1: Mayer Multiple** = preço / média dos últimos 200 fechamentos diários. A SPEC também cita MVRV-Z, bandas de realized price e sentimento; o projeto ainda não tem esses dados (orçamento zero), então ficam para a versão 2, quando houver fonte gratuita e confiável.

## Regra (versão 1)
No primeiro fechamento diário de cada mês:
1. Entra na conta o aporte base = capital ÷ número de meses (igual ao benchmark de DCA).
2. Multiplicador pelo Mayer Multiple (M):

| M | Situação | Compra |
|---|---|---|
| < 0,8 | muito barato | 2 × o aporte base |
| 0,8 a 1,0 | barato | 1,5 × |
| 1,0 a 1,5 | normal | 1 × |
| 1,5 a 2,4 | caro | 0,5 × |
| ≥ 2,4 | euforia | nada; e vende 10% do BTC guardado |

3. A compra nunca passa do dinheiro disponível (o que não foi gasto nos meses caros fica guardado para os meses baratos).
4. Ordens a mercado na abertura do dia seguinte, com as mesmas taxas e filtros da corretora simulada.

## Como comparar
Com o **DCA comum** (mesmo aporte, mesmas datas): pelo **XIRR** (retorno por dinheiro aportado, levando em conta quando cada real entrou) e pelo valor final. O TWR também aparece, mas para estratégias de aporte o XIRR é a medida que importa.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa |
|---|---|---|
| Média | 200 dias | 100–365 |
| Faixas do M | 0,8 / 1,0 / 1,5 / 2,4 | ±20% |
| Multiplicadores | 2 / 1,5 / 1 / 0,5 / 0 | — |
| Venda na euforia | 10% ao mês | 0–25% |

## Modos de falha
- Alta longa sem voltar à média: compra menos que o DCA e fica para trás.
- Dinheiro parado em caixa por muito tempo (rende 0 no backtest).
- Poucos ciclos no período (2023–2026 tem só um ciclo completo): o resultado pode depender de um único fundo.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, fora da amostra e depois dos custos, o XIRR não superar o do DCA comum com o mesmo dinheiro aportado, ou se a vantagem vier de um único mês.

## Resultado da versão 1 (2026-12-09, dados reais 2023-01 a 2026-11)
- XIRR 7,6%, igual ao DCA comum (1.162,27 contra 1.161,11 USDT com 1.000 aportados). **Não passa** no critério de abandono.
- Motivo estrutural, não falta de sinal: houve 14 meses "baratos" (1,5× ou 2×), mas cada mês só entra o aporte do mês, e só 2 meses "caros" (0,5×) guardaram caixa. Na prática quase todo mês comprou 1×. O Mayer nunca passou de 1,68, então a venda em euforia não foi testada.
- No registro de experimentos esta versão aparece como 2 tentativas: a segunda rodada só acrescentou descrições aos parâmetros (par, intervalo, faixas) e o resultado é idêntico. O registro só aceita acréscimos, então a contagem fica um pouco mais conservadora.
- Ideia para uma versão 2 (será uma nova tentativa no registro, decidida depois de ver este resultado, o que aumenta o risco de sobreajuste): comprar normalmente só uma parte do aporte (ex.: 2/3) e guardar o resto como reserva para os meses baratos.
