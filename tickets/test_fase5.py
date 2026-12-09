"""Testes da Fase 5: integridade, reprocessamento, métricas e medição."""
import csv
import io
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import skipUnless
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import integridade, metricas, services, tasks
from .models import Compra, Evento, Ingresso, Notificacao, Pagamento

S = Compra.Status
SEM_ESPERA = {"pagamento": (0, 0), "ingressos": (0, 0), "notificacao": (0, 0)}


def novo_evento(total=10):
    return Evento.objects.create(
        nome="Show", local="Arena", data_hora=timezone.now() + timedelta(days=5),
        valor_unitario=Decimal("40.00"), quantidade_total=total, quantidade_disponivel=total,
    )


def nova_compra(ev, status=S.AGUARDANDO_PAGAMENTO, qtd=1, devolvida=False):
    return Compra.objects.create(
        nome_cliente="Ana", email="a@x.com", evento=ev, quantidade=qtd,
        valor_total=ev.valor_unitario * qtd, status=status, reserva_devolvida=devolvida,
    )


# --- Integridade ------------------------------------------------------------------------
class IntegridadeTests(TestCase):
    def test_estado_consistente(self):
        ev = novo_evento(10)
        c = nova_compra(ev, S.CONCLUIDO, qtd=2)
        Evento.objects.filter(pk=ev.pk).update(quantidade_disponivel=8)
        Pagamento.objects.create(compra=c, resultado="APROVADO")
        for n in (1, 2):
            Ingresso.objects.create(compra=c, evento=ev, nome_cliente="Ana", numero=n)
        Notificacao.objects.create(compra=c, destinatario="a@x.com", mensagem="ok", status_envio="ENVIADO")
        self.assertEqual(integridade.verificar(), [])

    def test_estoque_divergente(self):
        ev = novo_evento(10)
        nova_compra(ev, qtd=3)  # 3 reservados, mas a disponibilidade continua 10
        problemas = integridade.verificar()
        self.assertTrue(any("esperado=7" in p for p in problemas), problemas)

    def test_reserva_devolvida_conta_como_disponivel(self):
        ev = novo_evento(10)
        c = nova_compra(ev, S.PAGAMENTO_RECUSADO, qtd=3, devolvida=True)
        Pagamento.objects.create(compra=c, resultado="RECUSADO")
        self.assertEqual(integridade.verificar(), [])

    def test_ingressos_duplicados_sao_detectados(self):
        ev = novo_evento(10)
        c = nova_compra(ev, S.EMITINDO_INGRESSOS, qtd=1)
        Evento.objects.filter(pk=ev.pk).update(quantidade_disponivel=9)
        for n in (1, 2):
            Ingresso.objects.create(compra=c, evento=ev, nome_cliente="Ana", numero=n)
        self.assertTrue(any("2 ingressos emitidos para 1" in p for p in integridade.verificar()))

    def test_concluida_incompleta(self):
        ev = novo_evento(10)
        nova_compra(ev, S.CONCLUIDO, qtd=1)
        Evento.objects.filter(pk=ev.pk).update(quantidade_disponivel=9)
        problemas = " ".join(integridade.verificar())
        self.assertIn("0/1 ingressos", problemas)
        self.assertIn("sem pagamento aprovado", problemas)
        self.assertIn("sem notificação", problemas)

    def test_recusada_sem_devolucao(self):
        ev = novo_evento(10)
        nova_compra(ev, S.PAGAMENTO_RECUSADO, qtd=1, devolvida=False)
        Evento.objects.filter(pk=ev.pk).update(quantidade_disponivel=9)
        self.assertTrue(any("sem devolução" in p for p in integridade.verificar()))

    def test_comando_ok_e_falha(self):
        ev = novo_evento(10)
        saida = io.StringIO()
        call_command("verificar_integridade", stdout=saida)
        self.assertIn("Integridade OK", saida.getvalue())
        nova_compra(ev, qtd=3)  # estoque não abatido -> inconsistente
        with self.assertRaises(CommandError):
            call_command("verificar_integridade", stdout=io.StringIO(), stderr=io.StringIO())


# --- Reenfileirar ---------------------------------------------------------------------------
@override_settings(SIMULACAO_TEMPOS=SEM_ESPERA)
class ReenfileirarTests(TestCase):
    @patch("tickets.services.publicar_notificacao")
    @patch("tickets.services.publicar_emissao")
    @patch("tickets.services.publicar_pagamento")
    def test_reenfileirar_varias_vezes_nao_duplica(self, *_):
        ev = novo_evento(10)
        with self.captureOnCommitCallbacks(execute=True):
            c = services.criar_compra("Ana", "a@x.com", ev.pk, 2, simular_resultado="APROVADO")
        for tarefa in (tasks.processar_pagamento, tasks.emitir_ingressos, tasks.enviar_notificacao):
            with self.captureOnCommitCallbacks(execute=True):
                tarefa.apply(args=[c.pk])
        c.refresh_from_db()
        self.assertEqual(c.status, S.CONCLUIDO)

        with patch("tickets.services.publicar_pagamento") as pub:
            call_command("reenfileirar_tarefa", compra=c.pk, etapa="pagamentos", vezes=3, stdout=io.StringIO())
            self.assertEqual(pub.call_count, 3)
            pub.assert_called_with(c.pk)

        # O que o worker faria ao receber as mensagens repetidas:
        for _i in range(3):
            for tarefa in (tasks.processar_pagamento, tasks.emitir_ingressos, tasks.enviar_notificacao):
                with self.captureOnCommitCallbacks(execute=True):
                    tarefa.apply(args=[c.pk])
        self.assertEqual(Pagamento.objects.filter(compra=c).count(), 1)
        self.assertEqual(Ingresso.objects.filter(compra=c).count(), 2)
        self.assertEqual(Notificacao.objects.filter(compra=c).count(), 1)
        self.assertEqual(integridade.verificar(), [])

    def test_compra_inexistente(self):
        with self.assertRaises(CommandError):
            call_command("reenfileirar_tarefa", compra=999, etapa="pagamentos", stdout=io.StringIO())


# --- API do RabbitMQ -------------------------------------------------------------------------
class MetricasTests(TestCase):
    def test_fila_indisponivel_retorna_none(self):
        with patch("tickets.metricas.urllib.request.urlopen", side_effect=URLError("sem rede")):
            self.assertIsNone(metricas.consultar_fila("pagamentos"))

    def test_fila_parseia_json(self):
        resp = MagicMock()
        resp.__enter__.return_value = io.BytesIO(
            b'{"messages_ready": 7, "messages_unacknowledged": 2, "consumers": 3}'
        )
        with patch("tickets.metricas.urllib.request.urlopen", return_value=resp):
            self.assertEqual(
                metricas.consultar_fila("pagamentos"), {"ready": 7, "unacked": 2, "consumers": 3},
            )


# --- Comando de medição (pipeline executado de forma síncrona) --------------------------
@override_settings(SIMULACAO_TEMPOS=SEM_ESPERA)
class MedirEscalabilidadeTests(TransactionTestCase):
    """Cada publicação executa a tarefa correspondente na hora (sem broker)."""

    def _pipeline_sincrono(self):
        return (
            patch("tickets.services.publicar_pagamento", side_effect=lambda i: tasks.processar_pagamento.apply(args=[i])),
            patch("tickets.services.publicar_emissao", side_effect=lambda i: tasks.emitir_ingressos.apply(args=[i])),
            patch("tickets.services.publicar_notificacao", side_effect=lambda i: tasks.enviar_notificacao.apply(args=[i])),
        )

    def test_medicao_gera_csv_com_metricas(self):
        p1, p2, p3 = self._pipeline_sincrono()
        with tempfile.TemporaryDirectory() as tmp, p1, p2, p3:
            saida = Path(tmp) / "r.csv"
            call_command(
                "medir_escalabilidade", solicitacoes=10, taxa_recusa=20, sem_rabbit=True,
                esperar_consumidores=2, intervalo=0.01, saida=str(saida), stdout=io.StringIO(),
            )
            linhas = list(csv.DictReader(saida.open(encoding="utf-8")))
        self.assertEqual(len(linhas), 1)
        r = linhas[0]
        self.assertEqual(r["workers_pagamento"], "2")
        self.assertEqual((r["solicitacoes"], r["criadas"], r["rejeitadas"]), ("10", "10", "0"))
        self.assertEqual((r["concluidas"], r["recusadas"], r["erros"]), ("8", "2", "0"))
        self.assertEqual(r["integridade_ok"], "True")
        self.assertEqual(r["seg_pagamento"], "0")
        self.assertNotEqual(r["tempo_ultimo_pagamento_s"], "")
        self.assertEqual(Ingresso.objects.count(), 8)

    def test_segunda_execucao_acrescenta_linha_sem_repetir_cabecalho(self):
        p1, p2, p3 = self._pipeline_sincrono()
        with tempfile.TemporaryDirectory() as tmp, p1, p2, p3:
            saida = Path(tmp) / "r.csv"
            for _i in range(2):
                call_command("medir_escalabilidade", solicitacoes=10, sem_rabbit=True,
                             intervalo=0.01, saida=str(saida), stdout=io.StringIO())
            texto = saida.read_text(encoding="utf-8")
        self.assertEqual(texto.count("data,workers_pagamento"), 1)
        self.assertEqual(len(texto.strip().splitlines()), 3)

    def test_aborta_se_fila_nao_estiver_vazia(self):
        cheia = {"ready": 5, "unacked": 0, "consumers": 1}
        with patch("tickets.metricas.consultar_fila", return_value=cheia):
            with self.assertRaises(CommandError):
                call_command("medir_escalabilidade", solicitacoes=10, stdout=io.StringIO())
        self.assertEqual(Compra.objects.count(), 0)

    def test_aborta_se_numero_de_consumidores_diferente(self):
        fila = {"ready": 0, "unacked": 0, "consumers": 1}
        with patch("tickets.metricas.consultar_fila", return_value=fila), \
             patch("tickets.management.commands.medir_escalabilidade.time.sleep"), \
             patch("tickets.management.commands.medir_escalabilidade.time.monotonic", side_effect=[0, 1000]):
            with self.assertRaises(CommandError):
                call_command("medir_escalabilidade", solicitacoes=10, esperar_consumidores=3,
                             stdout=io.StringIO())


# --- Concorrência real (somente PostgreSQL) -----------------------------------------------------
@skipUnless(connection.vendor == "postgresql", "concorrência real exige PostgreSQL")
@patch("tickets.services.publicar_pagamento")
class ComprasSimultaneasComandoTests(TransactionTestCase):
    def test_estoque_respeitado_com_threads(self, _pub):
        saida = io.StringIO()
        call_command("compras_simultaneas", estoque=10, threads=40, ingressos=1, stdout=saida)
        self.assertIn("Compras aceitas: 10", saida.getvalue())
        self.assertEqual(Compra.objects.count(), 10)
