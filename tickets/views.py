from django.contrib import messages
from django.contrib.auth.mixins import UserPassesTestMixin
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views import View
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from . import services
from .forms import CompraForm, EventoForm
from .models import Compra, Evento


class StaffRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_active and self.request.user.is_staff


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
        return render(request, self.template_name, {"form": CompraForm(initial=initial), "eventos": eventos})

    def post(self, request):
        form = CompraForm(request.POST)
        eventos = Evento.objects.filter(status=Evento.Status.ATIVO)
        if form.is_valid():
            try:
                compra = services.criar_compra(
                    form.cleaned_data["nome_cliente"],
                    form.cleaned_data["email"],
                    form.cleaned_data["evento"].pk,
                    form.cleaned_data["quantidade"],
                )
            except services.ErroCompra as exc:
                form.add_error(None, str(exc))
            else:
                # Resposta imediata: o pagamento é processado em segundo plano.
                return redirect("compra_detalhe", pk=compra.pk)
        return render(request, self.template_name, {"form": form, "eventos": eventos})


def compra_detalhe(request, pk):
    compra = get_object_or_404(Compra.objects.select_related("evento"), pk=pk)
    return render(request, "tickets/compra_detalhe.html", {
        "compra": compra,
        "ingressos": compra.ingressos.all(),
    })
