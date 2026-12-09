# Testes de escalabilidade

Objetivo: medir como o número de workers de **pagamento** afeta o tempo de processamento e o acúmulo de mensagens nas filas.

## Como executar

```bash
./scripts/escalabilidade.sh
```

O script sobe a infraestrutura e, para cada número de workers (1, 2, 3) e cada tamanho de lote (10, 50, 100), roda `manage.py medir_escalabilidade` dentro do container `web`. Cada execução acrescenta uma linha em `docs/resultados_escalabilidade.csv`, e no final `scripts/gerar_relatorio.py` produz `docs/RESULTADOS_ESCALABILIDADE.md` com tabelas e gráficos.

Para rodar só um cenário (por exemplo, 2 workers e 50 solicitações):

```bash
WORKERS="2" TAMANHOS="50" ./scripts/escalabilidade.sh
```

Para repetir cada combinação e usar a média: `REPETICOES=3 ./scripts/escalabilidade.sh`. A bateria completa com os padrões leva cerca de 40 a 50 minutos (a maior parte é o cenário de 100 solicitações com 1 worker, ~12 minutos).

## Condições equivalentes (exigência do trabalho)

| Fator | Como é mantido igual |
|---|---|
| Quantidade de tarefas | Mesmo lote (10, 50, 100) em todos os cenários |
| Tempo simulado | Tempos **fixos** (MIN = MAX): pagamento 7 s, ingressos 4 s, notificação 1 s, dentro das faixas do enunciado (5–10, 3–5) |
| Concorrência por worker | `WORKER_CONCURRENCY=1` e `prefetch_multiplier=1` |
| Resultado dos pagamentos | 20% recusados, distribuídos de forma determinística (não depende de sorteio) |
| Estado inicial | O comando recusa iniciar se alguma fila não estiver vazia, e cria um evento novo com estoque suficiente a cada execução |
| Número de workers | O comando espera a fila `pagamentos` ter exatamente N consumidores (confere na API do RabbitMQ) antes de começar |
| Falhas | `FALHA_SIMULADA_PERCENTUAL=0` |

Mude os tempos com `SEG_PAGAMENTO`, `SEG_INGRESSOS`, `SEG_NOTIFICACAO` e a taxa de recusa com `TAXA_RECUSA`.

## O que é medido

| Métrica | Significado |
|---|---|
| `tempo_ultimo_pagamento_s` | Do início do lote até o último pagamento ser processado. **É a métrica principal**, pois é a etapa que muda com o número de workers de pagamento |
| `tempo_total_s` | Do início do lote até a última compra chegar a um status final (concluída, recusada ou erro) |
| `pico_*_ready` | Maior número de mensagens aguardando consumo em cada fila (amostrado a cada 0,5 s) |
| `throughput_compras_min` | Compras finalizadas por minuto |
| `integridade_ok` | Resultado de `verificar_integridade` ao final (estoque correto, sem duplicidades) |

## Resultado esperado (cálculo teórico, não é medição)

Com 1 consumidor processando uma tarefa por vez, o pagamento de `n` solicitações leva ⌈n ÷ workers⌉ × 7 s no melhor caso:

| Solicitações | 1 worker | 2 workers | 3 workers |
|---|---|---|---|
| 10 | 70 s | 35 s | 28 s |
| 50 | 350 s | 175 s | 119 s |
| 100 | 700 s | 350 s | 238 s |

Os valores medidos devem ficar próximos desses (um pouco acima, pela publicação das mensagens e pelo intervalo de consulta). O pico de mensagens na fila `pagamentos` deve ser quase igual ao tamanho do lote (n menos o que os workers já pegaram), e quanto mais workers, mais rápido a fila esvazia.

## Atenção: o gargalo pode mudar de etapa

Com apenas **1 worker de ingressos** (4 s por emissão), a emissão de 80 compras aprovadas leva ~320 s. Isso é mais do que o pagamento leva com 3 workers (238 s para 100 solicitações). Então, com mais workers de pagamento, o tempo **total** deixa de cair, porque o gargalo passa a ser a fila `ingressos`. Estimativa do tempo total (segundos) com os padrões acima:

| Solicitações | 1 worker | 2 workers | 3 workers |
|---|---|---|---|
| 10 | ~75 | ~40 | ~40 (limitado pela emissão) |
| 50 | ~355 | ~180 | ~168 (limitado pela emissão) |
| 100 | ~705 | ~355 | ~328 (limitado pela emissão) |

Isso não é um defeito: é o comportamento esperado de um pipeline, e vale a pena explicar na apresentação. O RabbitMQ Management mostra o acúmulo migrando de `pagamentos` para `ingressos`. Para comprovar, rode a mesma bateria com mais workers de ingressos e compare os tempos totais:

```bash
ESCALAR_INGRESSOS=3 WORKERS="3" ./scripts/escalabilidade.sh
```

(Mantenha o número de workers de ingressos fixo durante a comparação 1/2/3 de pagamento, para a comparação ser justa.)
