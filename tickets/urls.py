from django.urls import path

from . import views

urlpatterns = [
    path("", views.ComprarView.as_view(), name="comprar"),
    path("compras/<int:pk>/", views.compra_detalhe, name="compra_detalhe"),
    # Gerenciamento de eventos (staff)
    path("eventos/", views.EventoListView.as_view(), name="evento_list"),
    path("eventos/novo/", views.EventoCreateView.as_view(), name="evento_create"),
    path("eventos/<int:pk>/editar/", views.EventoUpdateView.as_view(), name="evento_update"),
    path("eventos/<int:pk>/excluir/", views.EventoDeleteView.as_view(), name="evento_delete"),
]
