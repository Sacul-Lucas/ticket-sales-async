from django.contrib import admin

from .models import Compra, Evento, Ingresso, LogErro, Notificacao, Pagamento


@admin.register(Evento)
class EventoAdmin(admin.ModelAdmin):
    list_display = ("nome", "data_hora", "valor_unitario", "quantidade_total", "quantidade_disponivel", "status")
    list_filter = ("status",)


@admin.register(Compra)
class CompraAdmin(admin.ModelAdmin):
    list_display = ("id", "nome_cliente", "evento", "quantidade", "valor_total", "status", "criado_em")
    list_filter = ("status",)
    readonly_fields = ("criado_em", "atualizado_em")


admin.site.register(Pagamento)
admin.site.register(Ingresso)
admin.site.register(Notificacao)
admin.site.register(LogErro)
