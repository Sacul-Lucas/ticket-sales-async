"""Testes das tarefas assíncronas (Fase 3).

As tarefas rodam em modo "eager" (task.apply), sem broker. A publicação da
etapa seguinte é interceptada com patch para verificar a ordem do fluxo.
"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from . import services, tasks
from .models import Compra, Evento, Ingresso, LogErro, Notificacao, Pagamento

S = Compra.Status
SEM_ESPERA = {"pagamento": (0, 0), "ingressos": (0, 0), "notificacao": (0, 0)}


def novo_evento(total=10):
    return Evento.objects.create(
        nome="Show", local="Arena", data_hora=timezone.now() + timedelta(days=5),
        valor_unitario="40.00", quantidade_total=total, quantidade_disponivel=total,
    )


@override_settings(SIMULACAO_TEMPOS=SEM_ESPERA, FALHA_SIMULADA_PERCENTUAL=0)
@patch("tickets.services.publicar_notificacao")
@patch("tickets.services.publicar_emissao")
@patch("tickets.services.publicar_pagamento")
class FluxoTarefasTests(TestCase):
    def _compra(self, qtd=3, total=10, **simulacao):
        ev = novo_evento(total)
        with self.captureOnCommitCallbacks(execute=True):
            compra = services.criar_compra("Ana", "ana@x.com", ev.pk, qtd, **simulacao)
        return ev, compra

    def _rodar(self, tarefa, compra):
        with self.captureOnCommitCallbacks(execute=True):
            return tarefa.apply(args=[compra.pk])

    # --- fluxo feliz -----------------------------------------------------
    def test_fluxo_completo_aprovado(self, pub_pag, pub_emi, pub_not):
        ev, compra = self._compra(qtd=3, simular_resultado="APROVADO")
        pub_pag.assert_called_once_with(compra.pk)

        self._rodar(tasks.processar_pagamento, compra)
        compra.refresh_from_db()
        self.assertEqual(compra.status, S.EMITINDO_INGRESSOS)
        self.assertEqual(compra.pagamento.resultado, "APROVADO")
        pub_emi.assert_called_once_with(compra.pk)
        pub_not.assert_not_called()  # etapa seguinte só depois da anterior

        self._rodar(tasks.emitir_ingressos, compra)
        compra.refresh_from_db()
        self.assertEqual(compra.status, S.AGUARDANDO_NOTIFICACAO)
        self.assertEqual(compra.ingressos.count(), 3)
        pub_not.assert_called_once_with(compra.pk)

        self._rodar(tasks.enviar_notificacao, compra)
        compra.refresh_from_db()
        self.assertEqual(compra.status, S.CONCLUIDO)
        self.assertEqual(Notificacao.objects.filter(compra=compra).count(), 1)
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 7)

    # --- pagamento recusado ----------------------------------------------
    def test_pagamento_recusado_devolve_reserva_e_interrompe_fluxo(self, pub_pag, pub_emi, pub_not):
        ev, compra = self._compra(qtd=4, simular_resultado="RECUSADO")
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 6)

        self._rodar(tasks.processar_pagamento, compra)
        compra.refresh_from_db()
        ev.refresh_from_db()
        self.assertEqual(compra.status, S.PAGAMENTO_RECUSADO)
        self.assertEqual(ev.quantidade_disponivel, 10)
        self.assertTrue(compra.reserva_devolvida)
        pub_emi.assert_not_called()

    # --- idempotência ----------------------------------------------------
    def test_reprocessar_pagamento_recusado_nao_devolve_duas_vezes(self, *_):
        ev, compra = self._compra(qtd=4, simular_resultado="RECUSADO")
        for _i in range(3):
            self._rodar(tasks.processar_pagamento, compra)
        ev.refresh_from_db()
        self.assertEqual(ev.quantidade_disponivel, 10)  # nunca acima do total
        self.assertEqual(Pagamento.objects.filter(compra=compra).count(), 1)

    def test_reprocessar_pagamento_aprovado_nao_duplica(self, pub_pag, pub_emi, pub_not):
        _ev, compra = self._compra(simular_resultado="APROVADO")
        self._rodar(tasks.processar_pagamento, compra)
        self._rodar(tasks.processar_pagamento, compra)  # mensagem duplicada
        self.assertEqual(Pagamento.objects.filter(compra=compra).count(), 1)
        compra.refresh_from_db()
        self.assertEqual(compra.status, S.EMITINDO_INGRESSOS)

    def test_reprocessar_emissao_nao_duplica_ingressos(self, pub_pag, pub_emi, pub_not):
        _ev, compra = self._compra(qtd=5, simular_resultado="APROVADO")
        self._rodar(tasks.processar_pagamento, compra)
        for _i in range(3):
            self._rodar(tasks.emitir_ingressos, compra)
        self.assertEqual(Ingresso.objects.filter(compra=compra).count(), 5)
        codigos = set(Ingresso.objects.filter(compra=compra).values_list("codigo", flat=True))
        self.assertEqual(len(codigos), 5)

    def test_reprocessar_notificacao_nao_duplica(self, pub_pag, pub_emi, pub_not):
        _ev, compra = self._compra(simular_resultado="APROVADO")
        self._rodar(tasks.processar_pagamento, compra)
        self._rodar(tasks.emitir_ingressos, compra)
        for _i in range(3):
            self._rodar(tasks.enviar_notificacao, compra)
        self.assertEqual(Notificacao.objects.filter(compra=compra).count(), 1)

    def test_emissao_parcial_e_completada_sem_duplicar(self, pub_pag, pub_emi, pub_not):
        """Simula worker que caiu após criar parte dos ingressos."""
        _ev, compra = self._compra(qtd=4, simular_resultado="APROVADO")
        self._rodar(tasks.processar_pagamento, compra)
        Ingresso.objects.create(compra=compra, evento=compra.evento, nome_cliente="Ana", numero=1)
        self._rodar(tasks.emitir_ingressos, compra)
        self.assertEqual(Ingresso.objects.filter(compra=compra).count(), 4)

    def test_nao_processa_pagamento_fora_de_ordem(self, *_):
        _ev, compra = self._compra(simular_resultado="APROVADO")
        Compra.objects.filter(pk=compra.pk).update(status=S.CONCLUIDO)
        res = self._rodar(tasks.processar_pagamento, compra)
        self.assertEqual(res.result, "ignorada")
        self.assertFalse(Pagamento.objects.exists())

    # --- falhas e retries --------------------------------------------------
    def test_falha_temporaria_recupera_com_novas_tentativas(self, pub_pag, pub_emi, pub_not):
        _ev, compra = self._compra(simular_resultado="APROVADO", simular_falhas=3,
                                   simular_falha_etapa="pagamentos")
        self._rodar(tasks.processar_pagamento, compra)
        compra.refresh_from_db()
        self.assertEqual(compra.status, S.EMITINDO_INGRESSOS)  # 3 falhas + sucesso
        self.assertEqual(Pagamento.objects.filter(compra=compra).count(), 1)

    def test_tentativas_esgotadas_vai_para_erro_e_devolve_reserva(self, *_):
        ev, compra = self._compra(qtd=2, simular_resultado="APROVADO", simular_falhas=4,
                                  simular_falha_etapa="pagamentos")
        self._rodar(tasks.processar_pagamento, compra)
        compra.refresh_from_db()
        ev.refresh_from_db()
        self.assertEqual(compra.status, S.ERRO)
        self.assertTrue(compra.reserva_devolvida)
        self.assertEqual(ev.quantidade_disponivel, 10)
        self.assertTrue(LogErro.objects.filter(compra=compra).exists())
        self.assertIn("Falha simulada", compra.ultimo_erro)

    def test_erro_na_notificacao_nao_devolve_reserva(self, pub_pag, pub_emi, pub_not):
        ev, compra = self._compra(qtd=2, simular_resultado="APROVADO", simular_falhas=4,
                                  simular_falha_etapa="notificacoes")
        self._rodar(tasks.processar_pagamento, compra)
        self._rodar(tasks.emitir_ingressos, compra)
        self._rodar(tasks.enviar_notificacao, compra)
        compra.refresh_from_db()
        ev.refresh_from_db()
        self.assertEqual(compra.status, S.ERRO)
        self.assertFalse(compra.reserva_devolvida)
        self.assertEqual(ev.quantidade_disponivel, 8)  # ingressos emitidos continuam válidos
        self.assertEqual(compra.ingressos.count(), 2)

    def test_erro_na_emissao_cancela_ingressos_e_devolve_reserva(self, pub_pag, pub_emi, pub_not):
        ev, compra = self._compra(qtd=2, simular_resultado="APROVADO", simular_falhas=4,
                                  simular_falha_etapa="ingressos")
        self._rodar(tasks.processar_pagamento, compra)
        self._rodar(tasks.emitir_ingressos, compra)
        compra.refresh_from_db()
        ev.refresh_from_db()
        self.assertEqual(compra.status, S.ERRO)
        self.assertEqual(ev.quantidade_disponivel, 10)

    # --- retomada após queda do worker -------------------------------------
    def test_retoma_emissao_se_worker_caiu_antes_de_publicar(self, pub_pag, pub_emi, pub_not):
        _ev, compra = self._compra(simular_resultado="APROVADO")
        self._rodar(tasks.processar_pagamento, compra)
        pub_emi.reset_mock()
        # Mensagem de pagamento reentregue (ACK não chegou a ser enviado):
        self._rodar(tasks.processar_pagamento, compra)
        pub_emi.assert_called_once_with(compra.pk)
        self.assertEqual(Pagamento.objects.filter(compra=compra).count(), 1)
