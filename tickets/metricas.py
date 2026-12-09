"""Apoio às medições (Fase 5): estatísticas das filas e evento de teste."""
import base64
import json
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import Evento

FILAS = ("pagamentos", "ingressos", "notificacoes")


def consultar_fila(nome, timeout=3):
    """Lê a fila na API do RabbitMQ Management.

    Retorna {"ready", "unacked", "consumers"} ou None se a API estiver
    indisponível (ou a fila ainda não existir).
    """
    url = f"http://{settings.RABBITMQ_HOST}:{settings.RABBITMQ_MGMT_PORT}/api/queues/%2F/{nome}"
    credenciais = f"{settings.RABBITMQ_USER}:{settings.RABBITMQ_PASSWORD}".encode()
    req = urllib.request.Request(
        url, headers={"Authorization": "Basic " + base64.b64encode(credenciais).decode()}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (host vem das settings)
            dados = json.load(resp)
    except (OSError, ValueError):
        return None
    return {
        "ready": dados.get("messages_ready", 0),
        "unacked": dados.get("messages_unacknowledged", 0),
        "consumers": dados.get("consumers", 0),
    }


def consultar_todas_as_filas():
    return {nome: consultar_fila(nome) for nome in FILAS}


def criar_evento_de_teste(nome, estoque):
    return Evento.objects.create(
        nome=nome,
        descricao="Evento criado automaticamente para testes.",
        local="Arena de Testes",
        data_hora=timezone.now() + timedelta(days=30),
        valor_unitario="50.00",
        quantidade_total=estoque,
        quantidade_disponivel=estoque,
        status=Evento.Status.ATIVO,
    )
