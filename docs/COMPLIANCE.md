# COMPLIANCE.md — v1 (2026-12-15)

> Não é parecer jurídico nem contábil. A v0 (2026-12-08) listava pontos ❓ para validar com contador; o Fellipe trouxe as respostas em 2026-12-15 (seção 5). Rever antes do piloto real (portão F8.03).

## 1. Escopo atual
Pessoa física, Brasil, Binance spot, sem alavancagem, sem derivativos, sem saque automatizado.

## 2. Banco Central (Resoluções BCB 519, 520 e 521)
- Vigência: 02/02/2026; reporte das operações da Res. 521 a partir de 04/05/2026 ✔ (Agência Brasil, nov/2025).
- A Res. 521 trata como operação de câmbio a transferência de ativo virtual para ou a partir de carteira autocustodiada e a compra/venda de ativos referenciados em moeda fiduciária (stablecoins) ✔.
- ✔ (contador, 2026-12-15) Autorização da Binance como SPSAV ainda pendente: sem risco para o usuário.
- ✔ (contador, 2026-12-15) Manter caixa em USDT: sem risco para o usuário.

## 3. Receita Federal
- Isenção de R$ 35 mil/mês em vendas para exchange nacional continua valendo (MP 1.303/2025 caducou) — fonte secundária ✔.
- Exchange estrangeira: Lei 14.754/2023, 15% anual, sem isenção — fonte secundária ✔.
- IN RFB 1.888/2019: exchanges nacionais reportam; em estrangeiras, o próprio contribuinte reporta acima de R$ 30 mil/mês ✔ (fonte secundária). DeCripto (IN RFB 2.291/2025): a exchange nacional faz o reporte ✔ (contador, 2026-12-15).
- ✔ **Enquadramento da Binance para IR: regime nacional desde 29/10/2026** (Binance Brasil), com isenção de R$ 35 mil/mês em vendas (contador, 2026-12-15). O módulo fiscal usa o regime nacional.
- Decisão do Fellipe: o teto de R$ 35 mil gera só alertas (DECISIONS_LOG #3).

## 3a. Como o sistema conta as vendas do mês (decisão do Fellipe, 2026-12-15, DECISIONS_LOG #15)
- O teto de R$ 35 mil soma **todas as vendas do CPF**: robô e posições pessoais do Fellipe.
- Trocas de cripto por USDT **entram na soma**. O contador entende que a troca por USDT não é venda, mas a Receita (Solução de Consulta Cosit 214/2021) trata a troca entre criptoativos como alienação. Fica a contagem conservadora.
- Prejuízo de um mês **não é compensado** nos meses seguintes.
- Continua só alerta (70% e 90% do teto), sem bloquear ordens (`alerta_vendas_mensais_brl` em `configs/base.yaml`).

## 4. Integridade de mercado
Proibido implementar spoofing, layering, wash trading, pump and dump, front-running ou contornar KYC/restrições regionais (SPEC §4.12).

## 5. Validação com contador (F0.21, 2026-12-15)
Respostas trazidas pelo Fellipe, na ordem das perguntas do painel:
1. Binance Brasil no regime nacional desde 29/10/2026, com a isenção de R$ 35 mil/mês: **sim**.
2. Troca de cripto por USDT conta como venda? **Não conta**, segundo o contador. O sistema segue contando (seção 3a), por divergir da Cosit 214/2021.
3. O teto soma as vendas do robô e as pessoais (mesmo CPF): **sim**.
4. Compensar prejuízo entre meses: **não**.
5. DeCripto (IN RFB 2.291/2025): reporte pela exchange nacional, **correto**.
6. Caixa em USDT e licença SPSAV pendente: **sem risco**.

## 6. Fontes
- <https://agenciabrasil.ebc.com.br/economia/noticia/2025-11/banco-central-estabelece-regras-para-o-mercado-de-criptoativos>
- <https://www.estrategiaconcursos.com.br/blog/tributacao-criptoativos-brasil-2026/amp/>
