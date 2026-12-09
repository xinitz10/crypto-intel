# Strategy card — C1: rompimento de volatilidade (compressão → expansão)

- **Sleeve:** curto prazo
- **Versão:** 1 (2026-12-08)
- **Situação:** em pesquisa (backtest). Não aprovada para paper.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1). Mudança de parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.

## Hipótese
Depois de um período de **pouca oscilação** (compressão), o preço costuma sair com um movimento forte (expansão). Se a saída for **para cima**, com **volume acima do normal** e **compradores agressivos dominando**, e o mercado estiver em **alta de fundo**, a chance de o movimento continuar por algumas horas ou dias é maior do que a de voltar.

## Racional econômico
- Períodos calmos acumulam ordens pendentes (stops e ordens de entrada) logo acima e abaixo da faixa; quando o preço rompe, essas ordens disparam em sequência.
- Volume alto e predominância de compras a mercado indicam participação real, não um pico isolado.
- O filtro de regime evita comprar rompimentos contra a tendência maior, que falham com mais frequência.

## Dados
- Candles de **4 horas** da Binance spot (`available_time` = fechamento + 2 s), com o volume comprado a mercado (taker buy) de cada candle, que serve como aproximação do fluxo de ordens (CVD).
- Universo inicial: BTCUSDT e ETHUSDT. Período: 2023-01 a 2026-11. Os primeiros 180 candles (30 dias) são só aquecimento.
- 4 horas, e não 1 hora: com capital pequeno as taxas pesam; menos sinais e stops mais largos baixam a razão custo/risco (SPEC §8).

## Regra (versão 1)
A cada fechamento de 4 horas, para cada ativo:
1. **Compressão:** a largura das Bandas de Bollinger de 20 candles (4 desvios-padrão dividido pela média) do candle **anterior** está entre as 20% menores dos últimos 120 candles.
2. **Rompimento:** o fechamento passa da **máxima dos 20 candles anteriores**.
3. **Volume:** volume do candle ≥ **1,5 ×** a média dos 20 anteriores.
4. **Fluxo (CVD):** compras a mercado > 55% do volume do candle.
5. **Regime:** fechamento acima da média dos últimos **180 candles** (≈ 30 dias).
6. Se 1 a 5 valem e não há posição: `LONG`, com **saída de proteção** = fechamento − **2 × ATR(14)**.
7. Com posição aberta, a saída sobe junto (nunca desce): maior fechamento desde a entrada − **3 × ATR(14)**. Sai (`FLAT`) quando o fechamento fica abaixo da saída ou depois de **30 candles** (5 dias), o que vier primeiro.
8. Tamanho pelo risco por operação (0,25% da subcarteira) até o teto de 20% por ativo; o controle de risco veta se o custo passar do limite da razão custo/risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Janela das bandas / do rompimento | 20 / 20 | 10–40 |
| Percentil da compressão (sobre 120) | 20% | 10–35% |
| Volume mínimo | 1,5× | 1,2–2,5× |
| Compras a mercado | > 55% | 50–60% |
| Regime | média de 180 | 90–360 |
| Stop inicial / móvel | 2× / 3× ATR(14) | 1,5–3× / 2–4× |
| Tempo máximo | 30 candles | 12–60 |

## Comportamento esperado por regime
- **Alta com pausas** (consolidações seguidas de novas máximas): melhor cenário.
- **Lateral**: o filtro de regime e o de volume devem bloquear a maior parte; os que passam tendem a falhar (rompimento falso).
- **Queda**: quase nenhum sinal (regime).

## Modos de falha
- Rompimentos falsos em série (sai no stop várias vezes seguidas).
- Custos: cada operação paga taxa e spread; o critério de abandono inclui o peso do custo.
- Poucos sinais: com 2 ativos e filtros estritos pode haver menos de 30 operações no período, insuficiente para concluir.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o resultado médio por operação for ≤ 0 ou o Sharpe < 0,5;
- o custo passar de 30% do resultado antes dos custos;
- o Deflated Sharpe ficar abaixo de 95% ou o PBO acima de 20% (`ci research validate`).

## Histórico
- 2026-12-08: primeira rodada com dados reais saiu errada por um defeito do simulador (a posição era reajustada a cada vela conforme a saída móvel subia, gerando ordens pequenas e taxas de 83% do resultado). Corrigido no commit 7725966: a C1 define o tamanho só na entrada. Como é correção de defeito, e não mudança de regra ou parâmetro, continua sendo a versão 1 e a mesma tentativa no registro de experimentos (o registro guarda as duas execuções, com run ids diferentes).
- 2026-12-09: validação estatística com dados reais (`ci research validate --strategy c1`, 2023-01 a 2026-11, 27 variações rodadas no simulador completo). Sharpe 0,52; Deflated Sharpe 34,5% (precisa de 95%); PBO 88% (limite 20%); walk-forward 0,48 contra 0,45 da versão configurada; Monte Carlo: mediana +2,3% em quase 4 anos e, em 5% das histórias, perda maior que 2,7%. **Pelos critérios de abandono acima, a versão 1 não passa.** Não vai para paper nesta forma; qualquer reformulação vira versão 2 e nova tentativa no registro.
