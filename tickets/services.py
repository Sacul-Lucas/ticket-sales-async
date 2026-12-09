"""Regras de negócio. Usado tanto pela compra normal quanto pelo simulador."""
from celery import current_app
from django.db import transaction

from .models import Compra, Evento


class ErroCompra(Exception):
    """Erro de negócio ao criar uma compra."""


class EventoIndisponivel(ErroCompra):
    pass


class SemDisponibilidade(ErroCompra):
    pass


def publicar_pagamento(compra_id):
    """Publica a tarefa de pagamento na fila 'pagamentos'.

    Usa send_task (por nome) para o produtor não depender do código da tarefa.
    """
    current_app.send_task(
        "tickets.tasks.processar_pagamento",
        args=[compra_id],
        queue="pagamentos",
    )


@transaction.atomic
def criar_compra(nome_cliente, email, evento_id, quantidade):
    """Verifica disponibilidade, reserva os ingressos e registra a compra.

    - select_for_update() trava a linha do evento: compras simultâneas do mesmo
      evento são serializadas e nunca vendem acima do estoque.
    - A tarefa só é publicada em on_commit, depois que a compra existe no banco.
    """
    if quantidade < 1:
        raise ErroCompra("A quantidade deve ser de pelo menos 1 ingresso.")

    try:
        evento = Evento.objects.select_for_update().get(pk=evento_id)
    except Evento.DoesNotExist:
        raise EventoIndisponivel("Evento não encontrado.")

    if evento.status != Evento.Status.ATIVO:
        raise EventoIndisponivel("Este evento não está disponível para venda.")
    if evento.quantidade_disponivel < quantidade:
        raise SemDisponibilidade(
            f"Apenas {evento.quantidade_disponivel} ingresso(s) disponível(is)."
        )

    evento.quantidade_disponivel -= quantidade
    evento.save(update_fields=["quantidade_disponivel"])

    compra = Compra.objects.create(
        nome_cliente=nome_cliente,
        email=email,
        evento=evento,
        quantidade=quantidade,
        valor_total=evento.valor_unitario * quantidade,
        status=Compra.Status.AGUARDANDO_PAGAMENTO,
    )

    compra_id = compra.pk
    transaction.on_commit(lambda: publicar_pagamento(compra_id))
    return compra
