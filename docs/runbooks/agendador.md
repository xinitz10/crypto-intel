# Runbook: agendador (relatórios e dados que se atualizam sozinhos)

O agendador é um programa que fica ligado e faz tarefas em horários fixos (horário de Brasília):

| Quando | O que faz |
|---|---|
| Todo dia, 08:00 | Baixa os dados de fora do preço (Medo e Ganância, stablecoins, blockchain), as velas diárias novas e gera o relatório diário (`data/reports/daily/`) e o retrato do mercado |
| Segunda-feira, 08:15 | Gera o relatório semanal (`data/reports/weekly/`) |
| Ao ligar depois das 08:00 sem o relatório do dia | Gera o relatório do dia na hora |

Ele só **lê** o mercado: não envia ordens, não mexe no robô de treino e não usa chave de corretora. Se uma fonte de dados falhar, as outras continuam e o relatório sai mesmo assim; a parte "Saúde dos dados" avisa o atraso. Cada execução fica registrada no banco de dados; para ver as últimas: `uv run ci jobs`.

## Quando ligar
Depois do fim do treino de 14 dias (29/12), para não mexer no PC durante a contagem. Até lá, os mesmos passos podem ser feitos à mão:
```bash
uv run ci report daily      # atualiza tudo e gera o relatório do dia
uv run ci report semanal    # relatório da semana
```

## Ligar e conferir (no Ubuntu, dentro da pasta do projeto)
```bash
docker compose --profile agendador up -d --build
docker compose ps
docker compose logs --tail 20 scheduler
```
Na lista do `ps`, deve aparecer `scheduler` com estado `running` (ou `Up`). No log, a linha "Agendador ligado. Próximo relatório: ..." com a data e hora. Ele volta sozinho quando o Docker Desktop abre.

Se o log mostrar erro de banco de dados, confira se o `postgres` está `healthy` no `docker compose ps`.

## Desligar
```bash
docker compose stop scheduler
```
Desligar não apaga nada: os relatórios já gerados ficam em `data/reports/`.
