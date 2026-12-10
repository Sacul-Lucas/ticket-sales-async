# ticket_queue

Sistema de Venda de Ingressos com Django, RabbitMQ e Celery.

Identificador do projeto: `ticket_queue`

## Subindo o ambiente

```bash
docker compose --env-file .env up --build

docker compose down -v
docker builder prune -f
```

- Aplicação: http://localhost:8000
- RabbitMQ Management: http://localhost:15672 (guest / guest)

Criar superusuário:

```bash
docker compose exec web python manage.py createsuperuser
```

Escalar workers de pagamento:

```bash
docker compose up -d --scale worker_pagamentos=3
```

## Filas

| Fila | Responsabilidade | Worker |
|---|---|---|
| pagamentos | Processamento dos pagamentos | worker_pagamentos |
| ingressos | Emissão dos ingressos | worker_ingressos |
| notificacoes | Envio das confirmações | worker_notificacoes |

## Fluxo assíncrono (Fase 3)

```
Compra -> [pagamentos] processar_pagamento
              | aprovado                        | recusado -> reserva devolvida (fim)
              v
          [ingressos] emitir_ingressos
              v
          [notificacoes] enviar_notificacao -> CONCLUIDO
```

Garantias:

- `acks_late` + `reject_on_worker_lost`: a mensagem só é confirmada (ACK) ao fim da tarefa; se o worker morrer, ela volta para a fila.
- Idempotência: cada tarefa trava a compra (`select_for_update`) e confere status/flags antes de agir. `Pagamento` e `Notificacao` são `OneToOne`; `Ingresso` tem `UniqueConstraint(compra, numero)`; a devolução de reserva usa `reserva_devolvida`.
- Até 3 novas tentativas com backoff (5s, 10s, 20s). Esgotadas, a compra vai para `ERRO` e o erro fica em `LogErro`. Em `ERRO` por pagamento ou emissão a reserva é devolvida; por notificação não (os ingressos já foram emitidos).

### Simulação controlada de falhas

Logado como staff, o formulário de compra exibe os campos `[Demo]`:

| Campo | Efeito |
|---|---|
| Resultado do pagamento | Força APROVADO ou RECUSADO |
| Falhas temporárias | 1 a 3: recupera com retries. 4: esgota as tentativas e vai para ERRO |
| Etapa que falha | Pagamentos, ingressos, notificações ou todas |

Também é possível usar `FALHA_SIMULADA_PERCENTUAL` (falhas aleatórias) e os tempos `*_SEGUNDOS_MIN/MAX` no `.env`.

### Testes

```bash
docker compose exec web python manage.py test tickets
```

## Acompanhamento, painel e simulador (Fase 4)

| URL | Quem | O que faz |
|---|---|---|
| `/` | todos | Eventos disponíveis e formulário de compra |
| `/compras/<id>/` | quem tem o link | Acompanhamento: o status e os ingressos se atualizam sozinhos (consulta `/api/compras/<id>/status/` a cada 2 s e para ao chegar a CONCLUIDO, PAGAMENTO_RECUSADO ou ERRO) |
| `/painel/` | staff | Dashboard (8 indicadores, compras por status e as 100 últimas compras), atualizado a cada 2 s via `/api/dashboard/` |
| `/simulador/` | staff | Gera 10, 50 ou 100 solicitações com as mesmas regras da compra normal |
| `/eventos/` | staff | CRUD de eventos |
| http://localhost:15672 | - | RabbitMQ Management (filas, mensagens, consumidores) |

Simulador: além de 10/50/100, permite escolher o evento, os ingressos por compra e o percentual de pagamentos recusados (distribuídos de forma determinística, o que torna os testes de escalabilidade comparáveis). Solicitações acima do estoque são rejeitadas e contadas, sem nunca deixar a disponibilidade negativa.

Se o RabbitMQ estiver fora do ar no momento da compra, a compra vai para `ERRO` e a reserva é devolvida (em vez de ficar pendente para sempre).

## Testes de escalabilidade e demonstração (Fase 5)

Comandos de gerenciamento (rodam com `docker compose exec web python manage.py ...`):

| Comando | Para que serve |
|---|---|
| `medir_escalabilidade --solicitacoes 100 --esperar-consumidores 2` | Dispara um lote e mede tempo até o último pagamento, tempo total, pico de mensagens por fila e vazão. Grava em `docs/resultados_escalabilidade.csv` |
| `verificar_integridade` | Confere estoque correto e nunca negativo, ausência de ingressos, pagamentos ou notificações duplicados e de devolução dupla de reserva |
| `compras_simultaneas --estoque 10 --threads 50` | Compras realmente simultâneas (threads) contra o mesmo evento |
| `reenfileirar_tarefa --compra 1 --etapa pagamentos --vezes 3` | Reenvia uma tarefa para demonstrar a idempotência |

Bateria completa (1, 2 e 3 workers de pagamento × 10, 50 e 100 solicitações) e relatório com tabelas e gráficos:

```bash
./scripts/escalabilidade.sh
```

- Método, condições equivalentes e valores esperados: [`docs/ESCALABILIDADE.md`](docs/ESCALABILIDADE.md)
- Roteiro dos 11 testes obrigatórios com comandos: [`docs/ROTEIRO_TESTES_OBRIGATORIOS.md`](docs/ROTEIRO_TESTES_OBRIGATORIOS.md)
- Resultados medidos (gerados pelo script): `docs/RESULTADOS_ESCALABILIDADE.md`

### Estrutura

```
config/            settings, celery.py (filas e roteamento), urls
tickets/           models, services (regras), tasks (workers), views, forms, templates
tickets/management/commands/   medir_escalabilidade, verificar_integridade, compras_simultaneas, reenfileirar_tarefa
scripts/           escalabilidade.sh, gerar_relatorio.py
docs/              método, roteiro de testes, resultados
```
