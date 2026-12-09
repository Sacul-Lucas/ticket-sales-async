# fila_orbita_7294
"""Tarefas Celery do fluxo de compra.

    pagamentos   -> processar_pagamento  (5 a 10 s simulados)
    ingressos    -> emitir_ingressos     (3 a 5 s simulados)
    notificacoes -> enviar_notificacao   (1 a 2 s simulados)

Princípios usados em todas as tarefas
-------------------------------------
* Entrega "pelo menos uma vez": com acks_late + reject_on_worker_lost, uma
  mensagem só é confirmada (ACK) depois que a tarefa termina. Se o worker
  morrer, o RabbitMQ reentrega a mensagem a outro consumidor.
* Por isso toda tarefa é IDEMPOTENTE: ela trava a compra (select_for_update),
  confere o status/flags e, se o trabalho já foi feito, não repete nada.
* A etapa seguinte só é publicada (transaction.on_commit) depois que o status
  da etapa atual foi gravado, respeitando a ordem lógica do processo.
* O "tempo de processamento" (sleep) acontece FORA das transações, para o
  status ficar visível e para não segurar locks/conexões durante a espera.
* Falhas temporárias (ErroTransitorio, OperationalError) geram até 3 novas
  tentativas com backoff. Esgotadas, a compra vai para ERRO (on_failure).
"""
import logging
import random
import time

from celery import Task, shared_task
from django.conf import settings
from django.db import OperationalError, transaction

from . import services
from .models import Compra, Ingresso, LogErro, Notificacao, Pagamento

logger = logging.getLogger(__name__)

S = Compra.Status


class ErroTransitorio(Exception):
    """Falha temporária: a tarefa deve ser tentada novamente."""


RETRY_OPTS = dict(
    autoretry_for=(ErroTransitorio, OperationalError),
    max_retries=settings.TASK_MAX_RETRIES,
    default_retry_delay=settings.TASK_RETRY_BACKOFF,
    retry_backoff=settings.TASK_RETRY_BACKOFF,
    retry_backoff_max=settings.TASK_RETRY_BACKOFF_MAX,
    retry_jitter=False,
)


# --- Base das tarefas: registro de erros ------------------------------------
class EtapaTask(Task):
    etapa = ""

    @staticmethod
    def _compra_id(args, kwargs):
        return args[0] if args else kwargs.get("compra_id")

    def on_retry(self, exc, task_id, args, kwargs, einfo):
        """Chamado a cada nova tentativa agendada."""
        compra_id = self._compra_id(args, kwargs)
        logger.warning("[%s] compra %s: nova tentativa (%s)", self.name, compra_id, exc)
        _registrar_erro(self.name, compra_id, exc, einfo, tentativa=self.request.retries + 1)

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """Chamado quando a tarefa falha de vez (sem mais tentativas)."""
        compra_id = self._compra_id(args, kwargs)
        logger.error("[%s] compra %s: falhou definitivamente (%s)", self.name, compra_id, exc)
        _registrar_erro(self.name, compra_id, exc, einfo)
        _marcar_erro(compra_id, self.etapa)


def _registrar_erro(tarefa, compra_id, exc, einfo, tentativa=None):
    try:
        LogErro.objects.create(
            tarefa=tarefa, compra_id=compra_id, mensagem=str(exc)[:1000], traceback=str(einfo or ""),
        )
        if compra_id:
            campos = {"ultimo_erro": str(exc)[:1000]}
            if tentativa is not None:
                campos["tentativas"] = tentativa
            Compra.objects.filter(pk=compra_id).update(**campos)
    except Exception:  # registrar o erro nunca deve derrubar o worker
        logger.exception("Não foi possível registrar o erro da tarefa %s", tarefa)


def _marcar_erro(compra_id, etapa):
    """Leva a compra para ERRO e, quando seguro, devolve a reserva.

    * pagamentos: a compra não foi paga -> devolve a reserva.
    * ingressos: cancela ingressos emitidos parcialmente e devolve a reserva.
    * notificacoes: os ingressos já existem e são válidos -> NÃO devolve a
      reserva (evita vender de novo ingressos já emitidos).
    """
    if not compra_id:
        return
    try:
        with transaction.atomic():
            compra = Compra.objects.select_for_update().filter(pk=compra_id).first()
            if compra is None or compra.status in (S.CONCLUIDO, S.PAGAMENTO_RECUSADO, S.ERRO):
                return
            if etapa == "ingressos":
                compra.ingressos.update(status=Ingresso.Status.CANCELADO)
            if etapa in ("pagamentos", "ingressos"):
                services.devolver_reserva(compra)
            compra.status = S.ERRO
            compra.save(update_fields=["status", "atualizado_em"])
    except Exception:
        logger.exception("Não foi possível marcar a compra %s como ERRO", compra_id)


# --- Utilitários da simulação -------------------------------------------------
def _dormir(chave):
    minimo, maximo = settings.SIMULACAO_TEMPOS[chave]
    segundos = random.uniform(minimo, maximo) if maximo > minimo else minimo
    if segundos > 0:
        time.sleep(segundos)


def _simular_falha(task, compra, etapa):
    """Provoca falhas temporárias de forma controlada (para demonstração).

    1) Determinística: a compra pede N falhas (simular_falhas); as N primeiras
       execuções da tarefa falham e a seguinte funciona (se N <= 3).
       Com N >= 4 as 3 novas tentativas se esgotam e a compra vai para ERRO.
    2) Aleatória: FALHA_SIMULADA_PERCENTUAL (variável de ambiente).
    """
    tentativa = task.request.retries
    if (
        compra.simular_falhas
        and compra.simular_falha_etapa in ("", etapa)
        and tentativa < compra.simular_falhas
    ):
        raise ErroTransitorio(
            f"Falha simulada {tentativa + 1}/{compra.simular_falhas} na etapa '{etapa}'"
        )
    pct = settings.FALHA_SIMULADA_PERCENTUAL
    if pct and random.random() * 100 < pct:
        raise ErroTransitorio(f"Falha aleatória simulada na etapa '{etapa}'")


def _travar(compra_id):
    return Compra.objects.select_for_update().get(pk=compra_id)


def _avancar_para_emissao(compra_id):
    """PAGAMENTO_APROVADO -> EMITINDO_INGRESSOS e publica a tarefa de emissão.

    É seguro chamar mais de uma vez (também serve para retomar o fluxo quando
    o worker caiu entre gravar o pagamento e publicar a próxima tarefa).
    """
    with transaction.atomic():
        compra = _travar(compra_id)
        if compra.status == S.PAGAMENTO_APROVADO:
            compra.status = S.EMITINDO_INGRESSOS
            compra.save(update_fields=["status", "atualizado_em"])
        if compra.status == S.EMITINDO_INGRESSOS:
            transaction.on_commit(lambda: services.publicar_emissao(compra_id))


def _decidir_resultado(compra):
    if compra.simular_resultado in (Pagamento.Resultado.APROVADO, Pagamento.Resultado.RECUSADO):
        return compra.simular_resultado
    if random.random() < settings.PAGAMENTO_TAXA_APROVACAO:
        return Pagamento.Resultado.APROVADO
    return Pagamento.Resultado.RECUSADO


# --- 6.1 Pagamento --------------------------------------------------------------
@shared_task(bind=True, base=EtapaTask, etapa="pagamentos",
             name="tickets.tasks.processar_pagamento", **RETRY_OPTS)
def processar_pagamento(self, compra_id):
    # Passo A: valida e marca PROCESSANDO_PAGAMENTO (transação curta).
    with transaction.atomic():
        compra = _travar(compra_id)
        if compra.pagamento_processado:
            retomar = compra.status in (S.PAGAMENTO_APROVADO, S.EMITINDO_INGRESSOS)
        elif compra.status in (S.AGUARDANDO_PAGAMENTO, S.PROCESSANDO_PAGAMENTO):
            retomar = False
            if compra.status == S.AGUARDANDO_PAGAMENTO:
                compra.status = S.PROCESSANDO_PAGAMENTO
                compra.save(update_fields=["status", "atualizado_em"])
        else:
            return "ignorada"

    if compra.pagamento_processado:
        # Mensagem reentregue/duplicada: o pagamento NÃO é processado de novo.
        if retomar:
            _avancar_para_emissao(compra_id)
            return "retomada"
        return "ignorada"

    # Passo B: falha simulada e tempo de processamento (fora de transação).
    _simular_falha(self, compra, "pagamentos")
    _dormir("pagamento")

    # Passo C: grava o resultado de forma atômica e idempotente.
    with transaction.atomic():
        compra = _travar(compra_id)
        if compra.pagamento_processado:
            return "duplicada"  # outro consumidor já concluiu este pagamento

        resultado = _decidir_resultado(compra)
        Pagamento.objects.create(compra=compra, resultado=resultado)
        compra.pagamento_processado = True
        if resultado == Pagamento.Resultado.APROVADO:
            compra.status = S.PAGAMENTO_APROVADO
            compra.save(update_fields=["status", "pagamento_processado", "atualizado_em"])
        else:
            compra.status = S.PAGAMENTO_RECUSADO
            compra.save(update_fields=["status", "pagamento_processado", "atualizado_em"])
            services.devolver_reserva(compra)  # devolve uma única vez

    if resultado == Pagamento.Resultado.APROVADO:
        _avancar_para_emissao(compra_id)
    return resultado


# --- 6.2 Emissão de ingressos -------------------------------------------------
@shared_task(bind=True, base=EtapaTask, etapa="ingressos",
             name="tickets.tasks.emitir_ingressos", **RETRY_OPTS)
def emitir_ingressos(self, compra_id):
    compra = Compra.objects.filter(pk=compra_id).first()
    if compra is None:
        return "ignorada"
    if compra.status == S.AGUARDANDO_NOTIFICACAO:
        # Já emitido: apenas garante que a etapa seguinte foi publicada.
        services.publicar_notificacao(compra_id)
        return "retomada"
    if compra.status != S.EMITINDO_INGRESSOS:
        return "ignorada"

    _simular_falha(self, compra, "ingressos")
    _dormir("ingressos")

    with transaction.atomic():
        compra = _travar(compra_id)
        if compra.status != S.EMITINDO_INGRESSOS:
            return "duplicada"

        # A constraint (compra, numero) garante que reprocessar nunca duplica:
        # só criamos os números que ainda não existem.
        existentes = set(compra.ingressos.values_list("numero", flat=True))
        novos = [
            Ingresso(compra=compra, evento_id=compra.evento_id,
                     nome_cliente=compra.nome_cliente, numero=n)
            for n in range(1, compra.quantidade + 1) if n not in existentes
        ]
        Ingresso.objects.bulk_create(novos, ignore_conflicts=True)

        emitidos = compra.ingressos.count()
        if emitidos != compra.quantidade:
            raise RuntimeError(
                f"Ingressos emitidos ({emitidos}) diferente do comprado ({compra.quantidade})"
            )

        compra.status = S.AGUARDANDO_NOTIFICACAO
        compra.save(update_fields=["status", "atualizado_em"])
        transaction.on_commit(lambda: services.publicar_notificacao(compra_id))
    return f"{emitidos} ingresso(s) emitido(s)"


# --- 6.3 Notificação ------------------------------------------------------------
@shared_task(bind=True, base=EtapaTask, etapa="notificacoes",
             name="tickets.tasks.enviar_notificacao", **RETRY_OPTS)
def enviar_notificacao(self, compra_id):
    compra = Compra.objects.filter(pk=compra_id).first()
    if compra is None or compra.status != S.AGUARDANDO_NOTIFICACAO:
        return "ignorada"  # inclui CONCLUIDO: mensagem duplicada não reenvia

    _simular_falha(self, compra, "notificacoes")
    _dormir("notificacao")

    with transaction.atomic():
        compra = _travar(compra_id)
        if compra.status != S.AGUARDANDO_NOTIFICACAO:
            return "duplicada"

        codigos = ", ".join(str(i.codigo) for i in compra.ingressos.all())
        mensagem = (
            f"Olá, {compra.nome_cliente}! Sua compra #{compra.pk} de {compra.quantidade} "
            f"ingresso(s) para {compra.evento.nome} foi confirmada. Códigos: {codigos}"
        )
        # OneToOne + get_or_create: no máximo uma notificação por compra.
        Notificacao.objects.get_or_create(
            compra=compra,
            defaults={
                "destinatario": compra.email,
                "mensagem": mensagem,
                "status_envio": Notificacao.StatusEnvio.ENVIADO,
            },
        )
        compra.status = S.CONCLUIDO
        compra.save(update_fields=["status", "atualizado_em"])
    return "concluido"


@shared_task(name="tickets.tasks.ping")
def ping():
    """Tarefa de teste para validar o pipeline Django -> RabbitMQ -> worker."""
    return "pong"
