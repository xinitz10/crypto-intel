# Strategy card — M1: seguir tendência (trend following de série temporal)

- **Sleeve:** médio prazo
- **Versão:** 1 (2026-12-08)
- **Situação:** em pesquisa (backtest). Não aprovada para paper.
- **Escrito antes do primeiro teste**, como pede a SPEC §10.2 item 1. Qualquer mudança de parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.

## Hipótese
Preços de cripto têm **tendência**: um ativo que subiu nas últimas semanas e meses tende a continuar subindo mais do que cairia por acaso, e quedas longas tendem a continuar. Ficar comprado só quando a tendência é de alta e em caixa quando é de baixa deve reduzir as quedas grandes (drawdown) em relação a comprar e segurar, mesmo que perca parte da alta.

## Racional econômico
- Informação se espalha devagar e investidores reagem com atraso (subreação), depois em excesso (manada).
- Em cripto há fluxos persistentes (ETFs, tesourarias, alavancagem que se acumula e se desfaz em cascata).
- É o "baseline robusto clássico" da SPEC §8: se nem isso funcionar depois dos custos, estratégias mais complexas merecem ainda mais desconfiança.

## Dados
- Candles diários (1d) da Binance spot, `available_time` = fechamento + 2 s.
- Universo inicial: BTCUSDT e ETHUSDT (os dois ativos mais líquidos). Ampliar para o universo de até 15 ativos só na versão 2, depois do primeiro relatório.
- Período de teste: 2023-01 a 2026-11 (o que há guardado). Os primeiros 120 dias servem só de aquecimento (sem sinal).

## Regra (versão 1)
A cada fechamento diário, para cada ativo:
1. **Placar de tendência** = média do sinal (+1 / −1) do retorno nos últimos **20, 60 e 120 dias**.
2. Placar **> 0** → `LONG`; placar ≤ 0 → `FLAT` (spot: nunca vende a descoberto).
3. **Stop de referência** = fechamento − **3 × ATR(20)**. Serve para dimensionar a posição pelo risco por operação (0,25% do capital da subcarteira) e é registrado no sinal; a saída normal é o sinal virar `FLAT`.
4. **Volatilidade-alvo**: 40% ao ano por ativo (vol realizada de 30 dias); só reduz a posição.
5. Tamanho final = menor entre risco por operação, teto por ativo (20%, DECISIONS_LOG #13) e volatilidade-alvo, depois do controle de risco.
6. Só ajusta uma posição aberta se o novo tamanho diferir do atual em mais de **25%** (evita girar a carteira todo dia por pequenas variações).

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Janelas do placar | 20, 60, 120 dias | 10–40, 40–90, 90–200 |
| ATR / múltiplo do stop | 20 dias / 3× | 14–30 / 2–4× |
| Volatilidade-alvo | 40% a.a. | 20–60% |
| Faixa sem ajuste | 25% | 10–50% |

## Comportamento esperado por regime
- **Alta forte e longa** (2023, fim de 2024): fica comprado e ganha, mas menos que comprar e segurar, porque a posição é pequena e entra atrasada.
- **Queda longa** (2022, 2026): sai em poucas semanas; deve perder bem menos que comprar e segurar.
- **Lateral com sobe e desce**: pior cenário; entra e sai várias vezes e paga custos ("whipsaw").

## Consequência conhecida da configuração atual
Com risco de 0,25% por operação e stop de 3 × ATR diário (cerca de 8% a 12% do preço em BTC), a posição fica em torno de **2% a 3% da subcarteira por ativo**. O resultado em dinheiro vai ser pequeno. Compare pelo **Sharpe, pela queda máxima e pelo resultado por unidade de exposição**, não pelo valor final. Mudar o risco por operação é decisão do Fellipe e não faz parte deste card.

## Modos de falha
- Mercado lateral prolongado (custos de entrar e sair).
- Reversões em V (sai no fundo e volta atrasado).
- Correlação alta entre BTC e ETH: os dois sinais viram ao mesmo tempo, então diversificar entre eles ajuda pouco.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o Sharpe não superar o de comprar e segurar BTC **e** a queda máxima não for menor que a metade da dele;
- ou o resultado depender de um único período (por exemplo, todo o lucro vier de um só trimestre);
- ou o custo passar de 30% do resultado antes dos custos.
Aprovação para paper exige o protocolo completo da SPEC §10.2, cujas ferramentas (walk-forward, PBO, Deflated Sharpe) ainda serão construídas (F2.18).
