# Strategy card — M2: força relativa entre moedas (momentum cross-sectional)

- **Sleeve:** médio prazo
- **Versão:** 1 (2026-12-16)
- **Situação:** **reprovada** na versão 1 (2026-12-16). Não vai para paper. Ficha aprovada pelo Fellipe antes do teste.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1). Qualquer mudança de regra ou parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.

## Hipótese
Entre as moedas mais negociadas, as que **mais subiram nas últimas semanas, descontado o sobe-e-desce de cada uma**, tendem a continuar **melhores que as outras** nas semanas seguintes. Comprar só as 3 mais fortes, trocar uma vez por semana e ficar em caixa quando o mercado inteiro está em queda deve render mais por unidade de risco do que segurar BTC ou uma cesta igual de todas.

A diferença para a M1: a M1 olha **cada moeda sozinha** (subiu ou caiu?). A M2 **compara as moedas entre si** (quais estão mais fortes que as outras?).

## Racional econômico
- Atenção e dinheiro novo se concentram em poucas moedas de cada vez (narrativas, listagens, ETFs); esse fluxo costuma durar semanas, não dias.
- O efeito de "momentum entre ativos" é um dos mais estudados em finanças e também aparece em pesquisas com cripto (ex.: Liu, Tsyvinski e Wu, *Common Risk Factors in Cryptocurrency*, Journal of Finance, 2022). Estar na literatura não garante que funcione depois dos custos e no nosso período: por isso o teste.
- Dividir o retorno pela volatilidade evita escolher sempre a moeda mais louca, que sobe muito e cai muito.

## Dados
- Candles diários (1d) da Binance spot, `available_time` = fechamento + 2 s.
- **Universo point-in-time** de `configs/universe.yaml`: até 15 moedas, recalculado no 1º dia de cada mês só com o que se sabia naquele dia (volume, idade, sem stablecoins). Assim o teste não escolhe hoje as moedas que "sabemos" que deram certo.
- Período: 2023-01 a 2026-11 (o universo mensal começa em 2023-01; as velas desde 2022-06 servem para calcular o universo). Os primeiros 100 dias servem só de aquecimento.
- Período curto: quase não tem mercado de queda longa (a de 2022 fica antes do início), tem a alta longa de 2023–2024 e o que veio depois. O resultado vai ser lido com essa ressalva.
- Moedas que trocaram de nome (ex.: MATIC → POL) entram com o nome novo e só com a história do nome novo; moedas deslistadas continuam no teste enquanto estavam no universo (sem viés de sobrevivência). Moeda sem regras de negociação guardadas faz o teste parar com aviso, em vez de ser tirada em silêncio.

## Regra (versão 1)
1. **Regime (todo dia):** se o fechamento do BTC estiver abaixo da sua média de **100 dias**, a M2 fica toda em caixa (`FLAT` em tudo).
2. **Placar (toda segunda-feira, no fechamento de domingo, 00:00 UTC):** para cada moeda do universo daquele mês, placar = retorno dos últimos **28 dias** ÷ volatilidade diária dos mesmos 28 dias. Moeda com menos de 28 dias de história fica de fora.
3. **Compra:** as **3** moedas de maior placar, desde que o placar seja **positivo**, viram `LONG`.
4. **Faixa de tolerância:** uma moeda já comprada só sai na segunda-feira se cair para fora das **5** primeiras (evita trocar por diferenças pequenas e pagar taxa à toa).
5. **Saída de proteção (todo dia):** fechamento − **3 × ATR(20)** no dia da compra, subindo junto com o preço (nunca desce). Fechou abaixo, sai.
6. Moeda que sai do universo no mês seguinte é vendida na primeira segunda-feira do mês.
7. Tamanho pelo risco por operação (**0,25%** da subcarteira, usando a saída de proteção), até o teto de **20% por moeda** (DECISIONS_LOG #13), depois do controle de risco. Nada disso muda limites de risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Janela do placar | 28 dias | 14–56 |
| Quantas comprar / faixa de tolerância | 3 / 5 | 2–5 / N+1 a N+3 |
| Troca | semanal | semanal ou a cada 2 semanas |
| Média do regime (BTC) | 100 dias | 50–200 |
| Saída de proteção | 3 × ATR(20) | 2–4× |

## Comparações (benchmarks)
- Comprar e segurar BTC.
- Cesta igual de todas as moedas do universo, refeita todo mês.
- M1 com o mesmo período.

## Comportamento esperado por regime
- **Alta com rodízio entre moedas** (2023–2024): melhor cenário.
- **Queda geral** (ex.: 2022, fora do período): o regime do BTC deve deixar a M2 em caixa quase o tempo todo.
- **Viradas bruscas** (a mais forte de ontem desaba): pior cenário; a saída de proteção limita o estrago.

## Modos de falha
- Viradas rápidas: compra a moeda que acabou de subir e pega a queda logo depois.
- Custos: cada troca semanal paga taxa e spread; altcoins têm spread maior que BTC.
- Poucas moedas no universo em alguns meses deixam o placar pouco informativo.
- Sobreajuste: com 4 anos e meio de dados, qualquer conjunto de parâmetros pode parecer bom por acaso. Por isso os critérios abaixo exigem os testes estatísticos.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o Sharpe não superar o do melhor benchmark;
- a maior queda (drawdown) passar de 15%, o limite de queda total de médio + curto (DECISIONS_LOG);
- o custo passar de 30% do resultado antes dos custos;
- o PBO (chance de o resultado ser sorte de escolha de parâmetros) passar de 25% ou a probabilidade do Deflated Sharpe ficar abaixo de 90% (ROADMAP F6.x.2);
- houver menos de 60 operações no período: amostra pequena demais para concluir.

## Histórico
- 2026-12-16: versão 1 escrita e aprovada, antes de qualquer teste com dados reais. Correção de texto antes do teste: o período começa em 2023-01 (início do universo mensal), não em 2022-06; nenhuma regra ou parâmetro mudou.
- 2026-12-16: primeira rodada com dados reais, no PC do Fellipe (versão 509fccd, 2023-01 a 2026-11, 69 moedas passaram pelo universo). 4.000 → 4.310,97 USDT (1,9% ao ano), Sharpe 0,63, queda máxima 3,8%, 122 operações, custos 3,5% do resultado; as 5 melhores operações deram mais que todo o lucro. Benchmarks: comprar e segurar BTC 38,1% ao ano, Sharpe 0,93, queda 52,8%; cesta igual do universo −8,8% ao ano, Sharpe 0,20. Validação (27 variações): Deflated Sharpe 71,1%, PBO 59%, walk-forward −0,20 contra 0,52 da versão configurada. **Pelos critérios de abandono acima, a versão 1 não passa** (Sharpe abaixo do melhor benchmark, Deflated Sharpe abaixo de 90%, PBO acima de 25%).
- 2026-12-16: a conferência dessa rodada achou um defeito do simulador: um sinal de saída que chegava enquanto a compra da mesma moeda ainda não tinha sido executada era descartado (7 saídas perdidas na M2; a 1000SATS ficou presa de 08/2024 até o fim). Também uma compra de FTM foi recusada porque o teste usava o status de hoje (deslistada). Com a correção provisória, o Sharpe caiu para 0,53: a reprovação não muda. Os dois defeitos foram corrigidos no simulador (correção de defeito, não de regra): a M2 continua versão 1 e a mesma tentativa no registro.
