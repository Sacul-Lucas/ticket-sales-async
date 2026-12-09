from django import forms
from django.db import transaction

from .models import Evento


class EventoForm(forms.ModelForm):
    """Cadastro/edição de evento.

    A quantidade disponível não é editada diretamente: na criação ela é igual
    ao total; na edição é recalculada preservando os ingressos já vendidos.
    """

    class Meta:
        model = Evento
        fields = ["nome", "descricao", "local", "data_hora", "valor_unitario",
                  "quantidade_total", "status"]
        widgets = {
            "data_hora": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "descricao": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["data_hora"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"]

    def clean_quantidade_total(self):
        total = self.cleaned_data["quantidade_total"]
        if self.instance.pk:
            vendidos = self.instance.quantidade_vendida
            if total < vendidos:
                raise forms.ValidationError(
                    f"Já existem {vendidos} ingresso(s) reservados/vendidos; "
                    "o total não pode ser menor que isso."
                )
        return total

    @transaction.atomic
    def save(self, commit=True):
        evento = super().save(commit=False)
        if evento.pk:
            # Recalcula com a linha travada, para não conflitar com compras em curso.
            atual = Evento.objects.select_for_update().get(pk=evento.pk)
            vendidos = atual.quantidade_total - atual.quantidade_disponivel
            if evento.quantidade_total < vendidos:
                raise forms.ValidationError("Total menor que os ingressos já vendidos.")
            evento.quantidade_disponivel = evento.quantidade_total - vendidos
        else:
            evento.quantidade_disponivel = evento.quantidade_total
        if commit:
            evento.save()
        return evento


class CompraForm(forms.Form):
    nome_cliente = forms.CharField(label="Nome completo", max_length=200)
    email = forms.EmailField(label="E-mail")
    evento = forms.ModelChoiceField(
        label="Evento", queryset=Evento.objects.none(), empty_label="Selecione um evento",
    )
    quantidade = forms.IntegerField(label="Quantidade de ingressos", min_value=1, max_value=20, initial=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["evento"].queryset = Evento.objects.filter(
            status=Evento.Status.ATIVO, quantidade_disponivel__gt=0
        )
