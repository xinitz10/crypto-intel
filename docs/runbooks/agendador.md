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

## Ligar e conferir
Abra o Ubuntu (menu Iniciar do Windows, "Ubuntu") e entre na pasta do projeto:
```bash
cd ~/crypto-intel
```
Ligue **só o agendador**. O nome `scheduler` no fim é obrigatório: sem ele, o Docker reconstrói e **reinicia também o robô de treino** com o código novo.
```bash
docker compose --profile agendador up -d --build scheduler
docker compose ps
docker compose logs --tail 20 scheduler
```
- No `docker compose ps`, a linha `scheduler` deve mostrar `Up` ou `running` (quer dizer "ligado"). O `postgres` (o banco de dados) deve mostrar `healthy` ("saudável, respondendo").
- Se o `postgres` aparecer `starting`, espere 1 minuto e rode `docker compose ps` de novo. Se aparecer `unhealthy` ou não aparecer, pare aqui e me avise com a saída do comando.
- No log, deve aparecer a linha "Agendador ligado. Próximo relatório: ..." com a data e a hora.

Ele volta sozinho quando o Docker Desktop abre.

## Como saber que funcionou (no dia seguinte, depois das 08:00)
```bash
uv run ci jobs
```
Deve aparecer uma linha com `daily_report` e `ok` no horário das 08:00. Os nomes ficam em inglês no registro:
- `daily_report`: relatório diário feito pelo agendador;
- `daily_report_manual`: relatório diário feito à mão (`ci report daily`);
- `weekly_report`: relatório semanal (segunda-feira).

Se aparecer `FALHOU` em vez de `ok`, me avise com a saída do comando.

## Desligar
```bash
docker compose stop scheduler
```
Só o agendador para; o robô de treino continua ligado. Desligar não apaga nada: os relatórios já gerados ficam em `data/reports/`.

## Se o relatório for gerado à mão antes dos dados novos
O retrato do mercado de cada dia é guardado uma vez só. Se alguém rodar `ci report daily` antes de as fontes publicarem o dado do dia e depois rodar de novo, o segundo relatório pode ter uma nota um pouco diferente do retrato guardado (o log mostra `snapshot_differs_from_saved`). Não é erro nem olhar o futuro: o dado novo só chegou depois. Com o agendador às 08:00, isso não acontece.
