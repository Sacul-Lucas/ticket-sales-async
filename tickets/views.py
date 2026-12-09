from django.contrib import messages
from django.contrib.auth.mixins import UserPassesTestMixin
from django.db.models import Count, ProtectedError, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import CreateView, DeleteView, ListView, TemplateView, UpdateView

from . import services
from .forms import CompraForm, EventoForm, SimuladorForm
from .models import Compra, Evento, Ingresso, Pagamento

S = Compra.Status


class StaffRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_active and self.request.user.is_staff


class StaffApiMixin(StaffRequiredMixin):
    """APIs JSON respondem 403 (em vez de redirecionar para o login)."""
    raise_exception = True


# --- Etapa 4: CRUD de eventos (somente staff) --------------------------------
class EventoListView(StaffRequiredMixin, ListView):
    model = Evento
    template_name = "tickets/evento_list.html"
    context_object_name = "eventos"


class EventoCreateView(StaffRequiredMixin, CreateView):
    model = Evento
    form_class = EventoForm
    template_name = "tickets/evento_form.html"
    success_url = reverse_lazy("evento_list")

    def form_valid(self, form):
        messages.success(self.request, "Evento cadastrado.")
        return super().form_valid(form)


class EventoUpdateView(StaffRequiredMixin, UpdateView):
    model = Evento
    form_class = EventoForm
    template_name = "tickets/evento_form.html"
    success_url = reverse_lazy("evento_list")

    def form_valid(self, form):
        messages.success(self.request, "Evento atualizado.")
        return super().form_valid(form)


class EventoDeleteView(StaffRequiredMixin, DeleteView):
    model = Evento
    template_name = "tickets/evento_confirm_delete.html"
    success_url = reverse_lazy("evento_list")

    def form_valid(self, form):
        try:
            response = super().form_valid(form)
        except ProtectedError:
            messages.error(
                self.request,
                "Este evento possui compras e não pode ser excluído. "
                "Altere o status para CANCELADO ou ENCERRADO.",
            )
            return redirect("evento_list")
        messages.success(self.request, "Evento excluído.")
        return response


# --- Etapa 5: compra de ingressos --------------------------------------------
class ComprarView(View):
    template_name = "tickets/comprar.html"

    def get(self, request):
        initial = {}
        if request.GET.get("evento"):
            initial["evento"] = request.GET["evento"]
        eventos = Evento.objects.filter(status=Evento.Status.ATIVO)
        form = CompraForm(initial=initial, simulacao=request.user.is_staff)
        return render(request, self.template_name, {"form": form, "eventos": eventos})

    def post(self, request):
        form = CompraForm(request.POST, simulacao=request.user.is_staff)
        eventos = Evento.objects.filter(status=Evento.Status.ATIVO)
        if form.is_valid():
            dados = form.cleaned_data
            try:
                compra = services.criar_compra(
                    dados["nome_cliente"],
                    dados["email"],
                    dados["evento"].pk,
                    dados["quantidade"],
                    # Controles de demonstração só existem para staff.
                    simular_resultado=dados.get("simular_resultado", ""),
                    simular_falhas=dados.get("simular_falhas") or 0,
                    simular_falha_etapa=dados.get("simular_falha_etapa", ""),
                )
            except services.ErroCompra as exc:
                form.add_error(None, str(exc))
            else:
                # Resposta imediata: o pagamento é processado em segundo plano.
                return redirect("compra_detalhe", pk=compra.pk)
        return render(request, self.template_name, {"form": form, "eventos": eventos})


# --- Etapa 7: acompanhamento da compra -----------------------------------------
# Passo em andamento (0 pagamento, 1 emissão, 2 notificação, 4 = tudo concluído).
PASSO_ATIVO = {
    S.AGUARDANDO_PAGAMENTO: 0,
    S.PROCESSANDO_PAGAMENTO: 0,
    S.PAGAMENTO_APROVADO: 1,
    S.EMITINDO_INGRESSOS: 1,
    S.AGUARDANDO_NOTIFICACAO: 2,
    S.CONCLUIDO: 4,
}
STATUS_FINAIS = (S.CONCLUIDO, S.PAGAMENTO_RECUSADO, S.ERRO)


def _passo_da_falha(compra):
    """Em qual etapa a compra falhou (para destacar na tela)."""
    if compra.status == S.PAGAMENTO_RECUSADO:
        return 0
    if compra.status != S.ERRO:
        return None
    if not compra.pagamento_processado:
        return 0
    validos = compra.ingressos.exclude(status=Ingresso.Status.CANCELADO).count()
    return 2 if validos else 1


def compra_detalhe(request, pk):
    compra = get_object_or_404(Compra.objects.select_related("evento"), pk=pk)
    return render(request, "tickets/compra_detalhe.html", {"compra": compra})


@never_cache
def compra_status_api(request, pk):
    compra = get_object_or_404(Compra.objects.select_related("evento"), pk=pk)
    ingressos = []
    if compra.status in (S.AGUARDANDO_NOTIFICACAO, S.CONCLUIDO):
        # Ingressos ficam disponíveis a partir da emissão.
        ingressos = [
            {"numero": i.numero, "codigo": str(i.codigo), "status": i.status}
            for i in compra.ingressos.exclude(status=Ingresso.Status.CANCELADO)
        ]
    return JsonResponse({
        "id": compra.pk,
        "status": compra.status,
        "status_label": compra.get_status_display(),
        "passo_ativo": PASSO_ATIVO.get(compra.status),
        "passo_falha": _passo_da_falha(compra),
        "final": compra.status in STATUS_FINAIS,
        "tentativas": compra.tentativas,
        "erro": compra.ultimo_erro if compra.status == S.ERRO else "",
        "ingressos": ingressos,
    })


# --- Etapa 8: dashboard administrativo -------------------------------------------
PENDENTES = (
    S.AGUARDANDO_PAGAMENTO, S.PROCESSANDO_PAGAMENTO, S.PAGAMENTO_APROVADO,
    S.EMITINDO_INGRESSOS, S.AGUARDANDO_NOTIFICACAO,
)


class PainelView(StaffRequiredMixin, TemplateView):
    template_name = "tickets/painel.html"


@method_decorator(never_cache, name="dispatch")
class DashboardApiView(StaffApiMixin, View):
    def get(self, request):
        c = Compra.objects.aggregate(
            total=Count("id"),
            pendentes=Count("id", filter=Q(status__in=PENDENTES)),
            concluidas=Count("id", filter=Q(status=S.CONCLUIDO)),
            com_falha=Count("id", filter=Q(status=S.ERRO)),
        )
        p = Pagamento.objects.aggregate(
            aprovados=Count("id", filter=Q(resultado=Pagamento.Resultado.APROVADO)),
            recusados=Count("id", filter=Q(resultado=Pagamento.Resultado.RECUSADO)),
        )
        por_status = dict(Compra.objects.values_list("status").annotate(n=Count("id")))
        ultimas = Compra.objects.select_related("evento").order_by("-id")[:100]
        return JsonResponse({
            "total_eventos": Evento.objects.count(),
            "total_compras": c["total"],
            "compras_pendentes": c["pendentes"],
            "compras_concluidas": c["concluidas"],
            "pagamentos_aprovados": p["aprovados"],
            "pagamentos_recusados": p["recusados"],
            "ingressos_emitidos": Ingresso.objects.count(),
            "compras_com_falha": c["com_falha"],
            "por_status": {label: por_status.get(value, 0) for value, label in Compra.Status.choices},
            "compras": [
                {
                    "id": x.pk, "cliente": x.nome_cliente, "evento": x.evento.nome,
                    "quantidade": x.quantidade, "status": x.status,
                    "status_label": x.get_status_display(), "tentativas": x.tentativas,
                    "atualizado_em": x.atualizado_em.strftime("%H:%M:%S"),
                }
                for x in ultimas
            ],
        })


# --- Etapa 9: simulador de demanda -----------------------------------------------
class SimuladorView(StaffRequiredMixin, View):
    template_name = "tickets/simulador.html"

    def get(self, request):
        return render(request, self.template_name, {"form": SimuladorForm()})

    def post(self, request):
        form = SimuladorForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        d = form.cleaned_data
        resumo = services.simular_demanda(
            d["evento"].pk, int(d["total"]), d["ingressos_por_compra"], d["taxa_recusa"],
        )
        messages.success(
            self.request,
            f"{resumo['solicitadas']} solicitações geradas: {resumo['criadas']} compras criadas, "
            f"{resumo['rejeitadas']} rejeitadas por falta de estoque.",
        )
        return redirect("painel")
