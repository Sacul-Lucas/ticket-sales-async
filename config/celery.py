# fila_orbita_7294
import os

from celery import Celery
from kombu import Exchange, Queue

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("config")
app.config_from_object("django.conf:settings", namespace="CELERY")

# Três filas independentes e duráveis (requisito 5 do trabalho).
# Cada uma usa seu próprio exchange/routing key, então um worker dedicado
# (-Q pagamentos | ingressos | notificacoes) consome somente a sua fila.
app.conf.task_default_queue = "pagamentos"
app.conf.task_queues = (
    Queue("pagamentos", Exchange("pagamentos"), routing_key="pagamentos", durable=True),
    Queue("ingressos", Exchange("ingressos"), routing_key="ingressos", durable=True),
    Queue("notificacoes", Exchange("notificacoes"), routing_key="notificacoes", durable=True),
)

# Roteamento: cada tarefa vai para a sua fila.
app.conf.task_routes = {
    "tickets.tasks.processar_pagamento": {"queue": "pagamentos"},
    "tickets.tasks.emitir_ingressos": {"queue": "ingressos"},
    "tickets.tasks.enviar_notificacao": {"queue": "notificacoes"},
}

app.autodiscover_tasks()


@app.task(bind=True, ignore_result=True)
def debug_task(self):
    print(f"Request: {self.request!r}")
