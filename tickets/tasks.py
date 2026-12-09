# fila_orbita_7294
"""Tarefas Celery. Implementadas na Fase 3 (Etapa 6).

Fila 'pagamentos'   -> processar_pagamento
Fila 'ingressos'    -> emitir_ingressos
Fila 'notificacoes' -> enviar_notificacao
"""
from celery import shared_task


@shared_task(name="tickets.tasks.ping")
def ping():
    """Tarefa de teste para validar o pipeline Django -> RabbitMQ -> worker."""
    return "pong"
