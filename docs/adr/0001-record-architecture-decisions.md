# ADR-0001 — Registrar decisões de arquitetura

- Status: Aceita (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08

## Contexto
O projeto vai durar muitas sessões e mudar de stack ao longo do tempo. A SPEC (§5.3) exige ADR para qualquer desvio da stack padrão.

## Decisão
Usar ADRs curtas no formato Nygard (Contexto, Decisão, Alternativas, Consequências), numeradas em `docs/adr/NNNN-titulo.md`. Status possíveis: Proposta → Aceita | Rejeitada → Substituída por ADR-XXXX. Só o Fellipe muda o status para Aceita.

## Consequências
- Toda mudança de componente estrutural, limite de risco padrão ou fonte paga gera ADR.
- `CLAUDE.md` lista as ADRs aceitas para manter o contexto entre sessões.
