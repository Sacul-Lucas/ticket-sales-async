import threading
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from . import services
from .forms import EventoForm
from .models import Compra, Evento


def novo_evento(total=10, **kw):
    dados = dict(
        nome="Show", descricao="", local="Arena", data_hora=timezone.now() + timedelta(days=10),
        valor_unitario="50.00", quantidade_total=total, quantidade_disponivel=total,
    )
    dados.update(kw)
    return Evento.objects.create(**dados)


@patch("tickets.services.publicar_pagamento")
class CriarCompraTests(TestCase):
    def test_reserva_calcula_total_e_publica_apos_commit(self, publicar):
        ev = novo_evento(10)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            compra = services.criar_compra("Ana", "ana@x.com", ev.pk, 3)
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 7)
        self.assertEqual(str(compra.valor_total), "150.00")
        self.assertEqual(compra.status, Compra.Status.AGUARDANDO_PAGAMENTO)
        self.assertEqual(len(callbacks), 1)
        publicar.assert_called_once_with(compra.pk)

    def test_sem_disponibilidade(self, publicar):
        ev = novo_evento(2)
        with self.assertRaises(services.SemDisponibilidade):
            services.criar_compra("Ana", "ana@x.com", ev.pk, 3)
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 2)
        publicar.assert_not_called()

    def test_evento_inativo(self, publicar):
        ev = novo_evento(5, status=Evento.Status.CANCELADO)
        with self.assertRaises(services.EventoIndisponivel):
            services.criar_compra("Ana", "ana@x.com", ev.pk, 1)

    def test_constraint_impede_disponivel_negativo(self, publicar):
        ev = novo_evento(5)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Evento.objects.filter(pk=ev.pk).update(quantidade_disponivel=-1)


@patch("tickets.services.publicar_pagamento")
class EventoCrudTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user("adm", password="x", is_staff=True)

    def _dados(self, **kw):
        d = {"nome": "E", "descricao": "", "local": "L", "data_hora": "2030-01-01T20:00",
             "valor_unitario": "10.00", "quantidade_total": 10, "status": "ATIVO"}
        d.update(kw)
        return d

    def test_criacao_define_disponivel_igual_total(self, publicar):
        form = EventoForm(self._dados())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().quantidade_disponivel, 10)

    def test_edicao_preserva_vendidos(self, publicar):
        ev = novo_evento(10)
        services.criar_compra("Ana", "a@x.com", ev.pk, 4)
        ev.refresh_from_db()
        form = EventoForm(self._dados(quantidade_total=20), instance=ev)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().quantidade_disponivel, 16)

    def test_edicao_nao_permite_total_menor_que_vendidos(self, publicar):
        ev = novo_evento(10)
        services.criar_compra("Ana", "a@x.com", ev.pk, 6)
        ev.refresh_from_db()
        form = EventoForm(self._dados(quantidade_total=5), instance=ev)
        self.assertFalse(form.is_valid())
        self.assertIn("quantidade_total", form.errors)

    def test_exclusao_bloqueada_com_compras(self, publicar):
        ev = novo_evento(10)
        services.criar_compra("Ana", "a@x.com", ev.pk, 1)
        self.client.force_login(self.staff)
        self.client.post(reverse("evento_delete", args=[ev.pk]))
        self.assertTrue(Evento.objects.filter(pk=ev.pk).exists())

    def test_exclusao_sem_compras(self, publicar):
        ev = novo_evento(10)
        self.client.force_login(self.staff)
        self.client.post(reverse("evento_delete", args=[ev.pk]))
        self.assertFalse(Evento.objects.filter(pk=ev.pk).exists())

    def test_crud_exige_staff(self, publicar):
        resp = self.client.get(reverse("evento_list"))
        self.assertEqual(resp.status_code, 302)


@patch("tickets.services.publicar_pagamento")
class ComprarViewTests(TestCase):
    def test_post_redireciona_sem_aguardar_processamento(self, publicar):
        ev = novo_evento(10)
        resp = self.client.post(reverse("comprar"), {
            "nome_cliente": "Ana Souza", "email": "ana@x.com", "evento": ev.pk, "quantidade": 2,
        })
        compra = Compra.objects.get()
        self.assertRedirects(resp, reverse("compra_detalhe", args=[compra.pk]))

    def test_quantidade_acima_do_estoque_mostra_erro(self, publicar):
        ev = novo_evento(1)
        resp = self.client.post(reverse("comprar"), {
            "nome_cliente": "Ana", "email": "ana@x.com", "evento": ev.pk, "quantidade": 5,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Compra.objects.count(), 0)


@skipUnless(connection.vendor == "postgresql", "concorrência real exige PostgreSQL")
@patch("tickets.services.publicar_pagamento")
class ConcorrenciaTests(TransactionTestCase):
    def test_compras_simultaneas_nao_excedem_estoque(self, publicar):
        ev = novo_evento(10)
        resultados = []

        def comprar():
            try:
                services.criar_compra("X", "x@x.com", ev.pk, 1)
                resultados.append("ok")
            except services.SemDisponibilidade:
                resultados.append("sem")
            finally:
                connections.close_all()

        threads = [threading.Thread(target=comprar) for _ in range(30)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        ev.refresh_from_db()
        self.assertEqual(resultados.count("ok"), 10)
        self.assertEqual(ev.quantidade_disponivel, 0)
        self.assertEqual(Compra.objects.count(), 10)
