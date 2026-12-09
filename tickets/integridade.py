"""Verificação das invariantes do sistema (consistência após concorrência,
reprocessamentos, falhas e recuperação de workers)."""
from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce

from .models import Compra, Evento, Ingresso, Notificacao, Pagamento

S = Compra.Status


def verificar():
    """Retorna uma lista de problemas encontrados (vazia = tudo consistente)."""
    problemas = []

    # 1) Estoque. Invariante: disponível = total - (reservas ainda não devolvidas).
    #    Uma única consulta SQL, então o resultado é um retrato consistente.
    reservado = (
        Compra.objects.filter(evento=OuterRef("pk"), reserva_devolvida=False)
        .values("evento").annotate(s=Sum("quantidade")).values("s")
    )
    for ev in Evento.objects.annotate(reservado=Coalesce(Subquery(reservado), 0)):
        if ev.quantidade_disponivel < 0:
            problemas.append(f"Evento #{ev.pk}: disponibilidade negativa ({ev.quantidade_disponivel}).")
        if ev.quantidade_disponivel > ev.quantidade_total:
            problemas.append(f"Evento #{ev.pk}: disponibilidade acima do total.")
        esperado = ev.quantidade_total - ev.reservado
        if ev.quantidade_disponivel != esperado:
            problemas.append(
                f"Evento #{ev.pk} ({ev.nome}): disponível={ev.quantidade_disponivel}, "
                f"esperado={esperado} (total {ev.quantidade_total} - reservas ativas {ev.reservado})."
            )

    # 2) Ingressos duplicados: nunca mais ingressos do que o comprado.
    for c in Compra.objects.annotate(n=Count("ingressos")).filter(n__gt=0):
        if c.n > c.quantidade:
            problemas.append(f"Compra #{c.pk}: {c.n} ingressos emitidos para {c.quantidade} comprados.")

    # 3) Compras concluídas: pagamento aprovado, ingressos completos, notificação única.
    for c in Compra.objects.filter(status=S.CONCLUIDO).annotate(
        validos=Count("ingressos", filter=~Q(ingressos__status=Ingresso.Status.CANCELADO)),
    ):
        if c.validos != c.quantidade:
            problemas.append(f"Compra #{c.pk} CONCLUIDA com {c.validos}/{c.quantidade} ingressos.")
        if not Pagamento.objects.filter(compra=c, resultado=Pagamento.Resultado.APROVADO).exists():
            problemas.append(f"Compra #{c.pk} CONCLUIDA sem pagamento aprovado.")
        if not Notificacao.objects.filter(compra=c).exists():
            problemas.append(f"Compra #{c.pk} CONCLUIDA sem notificação registrada.")
        if c.reserva_devolvida:
            problemas.append(f"Compra #{c.pk} CONCLUIDA com a reserva devolvida.")

    # 4) Compras recusadas: reserva devolvida e nenhum ingresso.
    for c in Compra.objects.filter(status=S.PAGAMENTO_RECUSADO).annotate(n=Count("ingressos")):
        if not c.reserva_devolvida:
            problemas.append(f"Compra #{c.pk} RECUSADA sem devolução da reserva.")
        if c.n:
            problemas.append(f"Compra #{c.pk} RECUSADA mas com {c.n} ingresso(s) emitido(s).")

    return problemas
