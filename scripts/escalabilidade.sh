#!/usr/bin/env bash
# Bateria de testes de escalabilidade: 1, 2 e 3 workers de pagamento x 10, 50 e 100 solicitações.
#
# Condições mantidas iguais em todas as execuções (exigência do trabalho):
#   mesma quantidade de tarefas, mesmo tempo simulado (fixo) e concorrência 1 por worker.
#
# Uso:   ./scripts/escalabilidade.sh
# Opções (variáveis de ambiente):
#   WORKERS="1 2 3"            números de workers de pagamento a testar
#   TAMANHOS="10 50 100"       quantidades de solicitações
#   SEG_PAGAMENTO=7            tempo fixo do pagamento (s)   [padrão do trabalho: 5 a 10]
#   SEG_INGRESSOS=4            tempo fixo da emissão (s)     [padrão do trabalho: 3 a 5]
#   SEG_NOTIFICACAO=1          tempo fixo da notificação (s)
#   TAXA_RECUSA=20             % de pagamentos recusados (distribuídos de forma determinística)
#   ESCALAR_INGRESSOS=1        número de workers de ingressos (mantenha fixo na bateria)
#   REPETICOES=1               repetições de cada combinação
set -euo pipefail
cd "$(dirname "$0")/.."

WORKERS="${WORKERS:-1 2 3}"
TAMANHOS="${TAMANHOS:-10 50 100}"
SEG_PAGAMENTO="${SEG_PAGAMENTO:-7}"
SEG_INGRESSOS="${SEG_INGRESSOS:-4}"
SEG_NOTIFICACAO="${SEG_NOTIFICACAO:-1}"
TAXA_RECUSA="${TAXA_RECUSA:-20}"
ESCALAR_INGRESSOS="${ESCALAR_INGRESSOS:-1}"
REPETICOES="${REPETICOES:-1}"

# Tempos fixos (MIN = MAX), concorrência 1 e sem falhas aleatórias: lidos pelos containers.
export PAGAMENTO_SEGUNDOS_MIN="$SEG_PAGAMENTO" PAGAMENTO_SEGUNDOS_MAX="$SEG_PAGAMENTO"
export INGRESSOS_SEGUNDOS_MIN="$SEG_INGRESSOS" INGRESSOS_SEGUNDOS_MAX="$SEG_INGRESSOS"
export NOTIFICACAO_SEGUNDOS_MIN="$SEG_NOTIFICACAO" NOTIFICACAO_SEGUNDOS_MAX="$SEG_NOTIFICACAO"
export WORKER_CONCURRENCY=1 FALHA_SIMULADA_PERCENTUAL=0

echo ">> Subindo a infraestrutura (tempos: pag=${SEG_PAGAMENTO}s ing=${SEG_INGRESSOS}s not=${SEG_NOTIFICACAO}s)"
docker compose up -d --build db rabbitmq web worker_notificacoes
docker compose up -d --scale "worker_ingressos=${ESCALAR_INGRESSOS}" worker_ingressos

for w in $WORKERS; do
  echo
  echo "=============== ${w} worker(s) de pagamento ==============="
  docker compose up -d --scale "worker_pagamentos=${w}" worker_pagamentos
  for n in $TAMANHOS; do
    for r in $(seq 1 "$REPETICOES"); do
      echo "--- ${n} solicitações (repetição ${r}/${REPETICOES}) ---"
      docker compose exec -T web python manage.py medir_escalabilidade \
        --solicitacoes "$n" --taxa-recusa "$TAXA_RECUSA" --esperar-consumidores "$w" \
        --saida docs/resultados_escalabilidade.csv
    done
  done
done

echo
echo ">> Gerando o relatório (tabelas e gráficos) em docs/"
docker compose exec -T web python scripts/gerar_relatorio.py
echo ">> Pronto: docs/RESULTADOS_ESCALABILIDADE.md"
