from django.urls import path

from . import views

urlpatterns = [
    path("", views.ComprarView.as_view(), name="comprar"),
    # Acompanhamento da compra (página + API consultada por polling)
    path("compras/<int:pk>/", views.compra_detalhe, name="compra_detalhe"),
    path("api/compras/<int:pk>/status/", views.compra_status_api, name="compra_status_api"),
    # Gerenciamento de eventos (staff)
    path("eventos/", views.EventoListView.as_view(), name="evento_list"),
    path("eventos/novo/", views.EventoCreateView.as_view(), name="evento_create"),
    path("eventos/<int:pk>/editar/", views.EventoUpdateView.as_view(), name="evento_update"),
    path("eventos/<int:pk>/excluir/", views.EventoDeleteView.as_view(), name="evento_delete"),
    # Dashboard e simulador (staff)
    path("painel/", views.PainelView.as_view(), name="painel"),
    path("api/dashboard/", views.DashboardApiView.as_view(), name="dashboard_api"),
    path("simulador/", views.SimuladorView.as_view(), name="simulador"),
]
