"""Regras de negócio. Usado tanto pela compra normal quanto pelo simulador."""
import logging

from celery import current_app
from django.db import transaction
from django.db.models import F

from .models import Compra, Evento, LogErro

logger = logging.getLogger(__name__)


class ErroCompra(Exception):
    """Erro de negócio ao criar uma compra."""


class EventoIndisponivel(ErroCompra):
    pass


class SemDisponibilidade(ErroCompra):
    pass


# --- Publicação de tarefas (uma função por fila) ------------------------------
# send_task (por nome) deixa o produtor independente do código das tarefas.
def publicar_pagamento(compra_id):
    """Publica o pagamento. Se o broker estiver fora do ar, a compra não pode
    ficar "pendente para sempre": ela vai para ERRO e a reserva é devolvida."""
    try:
        current_app.send_task("tickets.tasks.processar_pagamento", args=[compra_id], queue="pagamentos")
    except Exception as exc:
        logger.exception("Falha ao publicar o pagamento da compra %s", compra_id)
        _falha_publicacao(compra_id, exc)


def _falha_publicacao(compra_id, exc):
    with transaction.atomic():
        compra = Compra.objects.select_for_update().filter(pk=compra_id).first()
        if compra is None or compra.status != Compra.Status.AGUARDANDO_PAGAMENTO:
            return
        devolver_reserva(compra)
        compra.status = Compra.Status.ERRO
        compra.ultimo_erro = f"Falha ao publicar a tarefa de pagamento: {exc}"[:1000]
        compra.save(update_fields=["status", "ultimo_erro", "atualizado_em"])
        LogErro.objects.create(
            tarefa="publicar_pagamento", compra=compra, mensagem=compra.ultimo_erro,
        )


def publicar_emissao(compra_id):
    current_app.send_task("tickets.tasks.emitir_ingressos", args=[compra_id], queue="ingressos")


def publicar_notificacao(compra_id):
    current_app.send_task("tickets.tasks.enviar_notificacao", args=[compra_id], queue="notificacoes")


@transaction.atomic
def criar_compra(nome_cliente, email, evento_id, quantidade,
                 simular_resultado="", simular_falhas=0, simular_falha_etapa=""):
    """Verifica disponibilidade, reserva os ingressos e registra a compra.

    - select_for_update() trava a linha do evento: compras simultâneas do mesmo
      evento são serializadas e nunca vendem acima do estoque.
    - A tarefa só é publicada em on_commit, depois que a compra existe no banco.
    - Os parâmetros simular_* servem apenas para demonstrações controladas.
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
        simular_resultado=simular_resultado or "",
        simular_falhas=simular_falhas or 0,
        simular_falha_etapa=simular_falha_etapa or "",
    )

    compra_id = compra.pk
    transaction.on_commit(lambda: publicar_pagamento(compra_id))
    return compra


def devolver_reserva(compra):
    """Devolve os ingressos reservados ao evento, no máximo uma vez.

    Deve ser chamada dentro de transaction.atomic() com a compra já travada
    (select_for_update). A flag reserva_devolvida impede devolução dupla.
    """
    if compra.reserva_devolvida:
        return False
    Evento.objects.filter(pk=compra.evento_id).update(
        quantidade_disponivel=F("quantidade_disponivel") + compra.quantidade
    )
    compra.reserva_devolvida = True
    compra.save(update_fields=["reserva_devolvida", "atualizado_em"])
    return True


# --- Simulador de demanda (Etapa 9) ---------------------------------------------
OPCOES_SIMULACAO = (10, 50, 100)


def simular_demanda(evento_id, total, ingressos_por_compra=1, taxa_recusa=None):
    """Gera `total` solicitações de compra usando o MESMO criar_compra() da
    compra normal (mesmas regras de estoque, status e publicação de tarefas).

    taxa_recusa: None = automático (sorteio pela taxa de aprovação);
    0 a 100 = percentual de pagamentos forçados como RECUSADO, distribuídos de
    forma determinística (assim os testes de escalabilidade são comparáveis).
    """
    criadas, rejeitadas = [], 0
    for i in range(total):
        resultado = ""
        if taxa_recusa is not None:
            recusa = (i + 1) * taxa_recusa // 100 > i * taxa_recusa // 100
            resultado = "RECUSADO" if recusa else "APROVADO"
        try:
            compra = criar_compra(
                f"Cliente Simulado {i + 1:03d}",
                f"cliente{i + 1:03d}@simulado.test",
                evento_id,
                ingressos_por_compra,
                simular_resultado=resultado,
            )
        except ErroCompra:
            rejeitadas += 1  # sem estoque / evento indisponível: regra de negócio respeitada
        else:
            criadas.append(compra.pk)
    return {"solicitadas": total, "criadas": len(criadas), "rejeitadas": rejeitadas, "ids": criadas}
