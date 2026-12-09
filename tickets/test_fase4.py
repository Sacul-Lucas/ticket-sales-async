"""Testes da Fase 4: acompanhamento, dashboard e simulador."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import services, tasks
from .models import Compra, Evento, Ingresso, LogErro, Pagamento

S = Compra.Status
SEM_ESPERA = {"pagamento": (0, 0), "ingressos": (0, 0), "notificacao": (0, 0)}


def novo_evento(total=10, **kw):
    dados = dict(
        nome="Show", local="Arena", data_hora=timezone.now() + timedelta(days=5),
        valor_unitario=Decimal("40.00"), quantidade_total=total, quantidade_disponivel=total,
    )
    dados.update(kw)
    return Evento.objects.create(**dados)


def nova_compra(evento, status=S.AGUARDANDO_PAGAMENTO, qtd=1, nome="Ana"):
    return Compra.objects.create(
        nome_cliente=nome, email="a@x.com", evento=evento, quantidade=qtd,
        valor_total=evento.valor_unitario * qtd, status=status,
    )


class StaffMixin:
    def setUp(self):
        self.staff = get_user_model().objects.create_user("adm", password="x", is_staff=True)


# --- Etapa 7: acompanhamento ---------------------------------------------------
class AcompanhamentoTests(TestCase):
    def test_pagina_de_detalhe_renderiza_com_polling(self):
        compra = nova_compra(novo_evento())
        resp = self.client.get(reverse("compra_detalhe", args=[compra.pk]))
        self.assertContains(resp, reverse("compra_status_api", args=[compra.pk]))
        self.assertContains(resp, "setTimeout(consultar")

    def test_api_em_andamento_nao_expoe_ingressos(self):
        compra = nova_compra(novo_evento(), status=S.PROCESSANDO_PAGAMENTO)
        d = self.client.get(reverse("compra_status_api", args=[compra.pk])).json()
        self.assertEqual(d["status"], "PROCESSANDO_PAGAMENTO")
        self.assertEqual(d["passo_ativo"], 0)
        self.assertFalse(d["final"])
        self.assertEqual(d["ingressos"], [])

    def test_api_concluida_lista_ingressos(self):
        ev = novo_evento()
        compra = nova_compra(ev, status=S.CONCLUIDO, qtd=2)
        for n in (1, 2):
            Ingresso.objects.create(compra=compra, evento=ev, nome_cliente="Ana", numero=n)
        d = self.client.get(reverse("compra_status_api", args=[compra.pk])).json()
        self.assertTrue(d["final"])
        self.assertEqual(d["passo_ativo"], 4)
        self.assertEqual([i["numero"] for i in d["ingressos"]], [1, 2])

    def test_api_recusado_e_erro_sao_finais(self):
        ev = novo_evento()
        rec = nova_compra(ev, status=S.PAGAMENTO_RECUSADO)
        d = self.client.get(reverse("compra_status_api", args=[rec.pk])).json()
        self.assertTrue(d["final"])
        self.assertEqual(d["passo_falha"], 0)
        err = nova_compra(ev, status=S.ERRO)
        err.ultimo_erro = "boom"
        err.save()
        d = self.client.get(reverse("compra_status_api", args=[err.pk])).json()
        self.assertTrue(d["final"])
        self.assertEqual(d["erro"], "boom")

    def test_api_compra_inexistente_404(self):
        self.assertEqual(self.client.get(reverse("compra_status_api", args=[999])).status_code, 404)

    def test_api_nao_usa_cache(self):
        compra = nova_compra(novo_evento())
        resp = self.client.get(reverse("compra_status_api", args=[compra.pk]))
        self.assertIn("no-cache", resp["Cache-Control"])

    @override_settings(SIMULACAO_TEMPOS=SEM_ESPERA)
    @patch("tickets.services.publicar_notificacao")
    @patch("tickets.services.publicar_emissao")
    @patch("tickets.services.publicar_pagamento")
    def test_status_acompanha_o_fluxo_real(self, *_):
        ev = novo_evento()
        with self.captureOnCommitCallbacks(execute=True):
            compra = services.criar_compra("Ana", "a@x.com", ev.pk, 2, simular_resultado="APROVADO")
        url = reverse("compra_status_api", args=[compra.pk])
        vistos = [self.client.get(url).json()["status"]]
        for tarefa in (tasks.processar_pagamento, tasks.emitir_ingressos, tasks.enviar_notificacao):
            with self.captureOnCommitCallbacks(execute=True):
                tarefa.apply(args=[compra.pk])
            vistos.append(self.client.get(url).json()["status"])
        self.assertEqual(vistos, ["AGUARDANDO_PAGAMENTO", "EMITINDO_INGRESSOS",
                                  "AGUARDANDO_NOTIFICACAO", "CONCLUIDO"])
        self.assertEqual(len(self.client.get(url).json()["ingressos"]), 2)


# --- Etapa 8: dashboard ---------------------------------------------------------------
class DashboardTests(StaffMixin, TestCase):
    def test_api_exige_staff(self):
        self.assertEqual(self.client.get(reverse("dashboard_api")).status_code, 403)
        comum = get_user_model().objects.create_user("u", password="x")
        self.client.force_login(comum)
        self.assertEqual(self.client.get(reverse("dashboard_api")).status_code, 403)

    def test_pagina_exige_staff(self):
        self.assertEqual(self.client.get(reverse("painel")).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("painel")).status_code, 200)

    def test_indicadores(self):
        ev = novo_evento(50)
        nova_compra(ev, S.AGUARDANDO_PAGAMENTO)
        nova_compra(ev, S.EMITINDO_INGRESSOS)
        c1 = nova_compra(ev, S.CONCLUIDO, qtd=2)
        c2 = nova_compra(ev, S.CONCLUIDO, qtd=1)
        c3 = nova_compra(ev, S.PAGAMENTO_RECUSADO)
        nova_compra(ev, S.ERRO)
        for c, r in ((c1, "APROVADO"), (c2, "APROVADO"), (c3, "RECUSADO")):
            Pagamento.objects.create(compra=c, resultado=r)
        for n in (1, 2):
            Ingresso.objects.create(compra=c1, evento=ev, nome_cliente="A", numero=n)
        Ingresso.objects.create(compra=c2, evento=ev, nome_cliente="A", numero=1)
        novo_evento()

        self.client.force_login(self.staff)
        d = self.client.get(reverse("dashboard_api")).json()
        self.assertEqual(d["total_eventos"], 2)
        self.assertEqual(d["total_compras"], 6)
        self.assertEqual(d["compras_pendentes"], 2)
        self.assertEqual(d["compras_concluidas"], 2)
        self.assertEqual(d["pagamentos_aprovados"], 2)
        self.assertEqual(d["pagamentos_recusados"], 1)
        self.assertEqual(d["ingressos_emitidos"], 3)
        self.assertEqual(d["compras_com_falha"], 1)
        self.assertEqual(len(d["compras"]), 6)
        self.assertEqual(d["por_status"]["Concluído"], 2)

    def test_lista_limitada_a_100(self):
        ev = novo_evento(500)
        Compra.objects.bulk_create([
            Compra(nome_cliente="X", email="x@x.com", evento=ev, quantidade=1, valor_total=1)
            for _ in range(120)
        ])
        self.client.force_login(self.staff)
        d = self.client.get(reverse("dashboard_api")).json()
        self.assertEqual(d["total_compras"], 120)
        self.assertEqual(len(d["compras"]), 100)


# --- Etapa 9: simulador ------------------------------------------------------------------
@patch("tickets.services.publicar_pagamento")
class SimuladorTests(StaffMixin, TestCase):
    def test_gera_solicitacoes_dentro_do_estoque(self, pub):
        ev = novo_evento(50)
        with self.captureOnCommitCallbacks(execute=True):
            r = services.simular_demanda(ev.pk, 10, 1)
        self.assertEqual((r["criadas"], r["rejeitadas"]), (10, 0))
        self.assertEqual(pub.call_count, 10)
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 40)

    def test_respeita_estoque_e_nunca_fica_negativo(self, pub):
        ev = novo_evento(4)
        with self.captureOnCommitCallbacks(execute=True):
            r = services.simular_demanda(ev.pk, 10, 1)
        self.assertEqual((r["criadas"], r["rejeitadas"]), (4, 6))
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 0)
        self.assertEqual(Compra.objects.count(), 4)

    def test_taxa_de_recusa_deterministica(self, pub):
        ev = novo_evento(500)
        with self.captureOnCommitCallbacks(execute=True):
            services.simular_demanda(ev.pk, 100, 1, taxa_recusa=20)
        self.assertEqual(Compra.objects.filter(simular_resultado="RECUSADO").count(), 20)
        self.assertEqual(Compra.objects.filter(simular_resultado="APROVADO").count(), 80)

    def test_taxa_zero_e_cem(self, pub):
        ev = novo_evento(500)
        with self.captureOnCommitCallbacks(execute=True):
            services.simular_demanda(ev.pk, 10, 1, taxa_recusa=0)
            services.simular_demanda(ev.pk, 10, 1, taxa_recusa=100)
        self.assertEqual(Compra.objects.filter(simular_resultado="RECUSADO").count(), 10)

    def test_automatico_nao_forca_resultado(self, pub):
        ev = novo_evento(50)
        with self.captureOnCommitCallbacks(execute=True):
            services.simular_demanda(ev.pk, 10, 1, taxa_recusa=None)
        self.assertEqual(Compra.objects.exclude(simular_resultado="").count(), 0)

    def test_view_exige_staff(self, pub):
        self.assertEqual(self.client.get(reverse("simulador")).status_code, 302)
        self.assertEqual(self.client.post(reverse("simulador"), {"total": "10"}).status_code, 302)

    def test_view_gera_e_redireciona_para_painel(self, pub):
        ev = novo_evento(100)
        self.client.force_login(self.staff)
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(reverse("simulador"), {
                "total": "50", "evento": ev.pk, "ingressos_por_compra": 1, "taxa_recusa": "",
            })
        self.assertRedirects(resp, reverse("painel"))
        self.assertEqual(Compra.objects.count(), 50)

    def test_view_rejeita_quantidade_fora_das_opcoes(self, pub):
        ev = novo_evento(100)
        self.client.force_login(self.staff)
        resp = self.client.post(reverse("simulador"), {
            "total": "1000", "evento": ev.pk, "ingressos_por_compra": 1,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Compra.objects.count(), 0)


# --- Robustez: broker fora do ar na publicação ------------------------------------------
class FalhaDePublicacaoTests(TestCase):
    def test_broker_indisponivel_leva_a_erro_e_devolve_reserva(self):
        ev = novo_evento(10)
        with patch("tickets.services.current_app.send_task", side_effect=OSError("broker fora")):
            with self.captureOnCommitCallbacks(execute=True):
                compra = services.criar_compra("Ana", "a@x.com", ev.pk, 3)
        compra.refresh_from_db()
        ev.refresh_from_db()
        self.assertEqual(compra.status, S.ERRO)
        self.assertEqual(ev.quantidade_disponivel, 10)
        self.assertTrue(LogErro.objects.filter(compra=compra, tarefa="publicar_pagamento").exists())
