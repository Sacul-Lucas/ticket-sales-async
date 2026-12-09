"""Mede o desempenho do processamento para um lote de solicitações.

Uso típico (com o ambiente Docker no ar):

    docker compose exec -T web python manage.py medir_escalabilidade \\
        --solicitacoes 100 --esperar-consumidores 2

Métricas (uma linha em docs/resultados_escalabilidade.csv por execução):
  * tempo_ultimo_pagamento_s: do início do lote até o último pagamento ser
    processado (é a etapa que varia com o número de workers de pagamento).
  * tempo_total_s: do início do lote até a última compra chegar a um status final.
  * pico_*_ready: maior número de mensagens aguardando consumo em cada fila
    (amostrado a cada --intervalo segundos na API do RabbitMQ Management).
  * throughput: compras finalizadas por minuto.
"""
import csv
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max
from django.utils import timezone

from tickets import integridade, metricas, services
from tickets.models import Compra, Pagamento

S = Compra.Status
FINAIS = (S.CONCLUIDO, S.PAGAMENTO_RECUSADO, S.ERRO)

COLUNAS = [
    "data", "workers_pagamento", "solicitacoes", "criadas", "rejeitadas",
    "ingressos_por_compra", "taxa_recusa", "seg_pagamento", "seg_ingressos", "seg_notificacao",
    "tempo_publicacao_s", "tempo_ultimo_pagamento_s", "tempo_total_s", "throughput_compras_min",
    "pico_pagamentos_ready", "pico_ingressos_ready", "pico_notificacoes_ready",
    "concluidas", "recusadas", "erros", "integridade_ok",
]


def _faixa(chave):
    minimo, maximo = settings.SIMULACAO_TEMPOS[chave]
    return f"{minimo:g}" if minimo == maximo else f"{minimo:g}-{maximo:g}"


class Command(BaseCommand):
    help = "Dispara um lote de solicitações e mede tempos, picos de fila e vazão."

    def add_arguments(self, p):
        p.add_argument("--solicitacoes", type=int, required=True, help="Ex.: 10, 50 ou 100.")
        p.add_argument("--evento", type=int, help="Evento existente (padrão: cria um com estoque suficiente).")
        p.add_argument("--ingressos-por-compra", type=int, default=1)
        p.add_argument("--taxa-recusa", type=int, default=20, help="%% de pagamentos recusados (0-100).")
        p.add_argument("--esperar-consumidores", type=int,
                       help="Só inicia quando a fila 'pagamentos' tiver exatamente este número de workers.")
        p.add_argument("--timeout", type=int, default=3600, help="Segundos (padrão 3600).")
        p.add_argument("--intervalo", type=float, default=0.5, help="Amostragem das filas, em segundos.")
        p.add_argument("--saida", default="docs/resultados_escalabilidade.csv")
        p.add_argument("--sem-rabbit", action="store_true",
                       help="Não consulta a API do RabbitMQ (filas ficam sem métricas).")
        p.add_argument("--forcar", action="store_true", help="Ignora a verificação de filas vazias.")

    # ------------------------------------------------------------------
    def handle(self, *args, **o):
        n = o["solicitacoes"]
        if n < 1 or not 0 <= o["taxa_recusa"] <= 100:
            raise CommandError("Parâmetros inválidos.")
        usar_rabbit = not o["sem_rabbit"]

        workers = self._preparar(o, usar_rabbit)

        evento_id = o["evento"]
        if not evento_id:
            estoque = n * o["ingressos_por_compra"]
            evento_id = metricas.criar_evento_de_teste(f"Escalabilidade {timezone.now():%d/%m %H:%M:%S}", estoque).pk

        self.stdout.write(
            f"Iniciando: {n} solicitações · workers de pagamento: {workers if workers is not None else '?'} · "
            f"tempos simulados (s): pagamento={_faixa('pagamento')} ingressos={_faixa('ingressos')} "
            f"notificação={_faixa('notificacao')} · recusa={o['taxa_recusa']}%"
        )

        t0 = timezone.now()
        resumo = services.simular_demanda(evento_id, n, o["ingressos_por_compra"], o["taxa_recusa"])
        t_pub = (timezone.now() - t0).total_seconds()
        ids = resumo["ids"]
        if not ids:
            raise CommandError("Nenhuma compra foi criada (estoque/evento indisponível).")
        self.stdout.write(f"{resumo['criadas']} compras criadas e publicadas em {t_pub:.1f}s.")

        picos = self._aguardar(ids, o, usar_rabbit, t0)
        linha = self._resumir(o, workers, resumo, t0, t_pub, picos, ids)
        self._gravar(o["saida"], linha)
        self._imprimir(linha)
        if not linha["integridade_ok"]:
            raise CommandError("Inconsistências detectadas. Rode: python manage.py verificar_integridade")

    # ------------------------------------------------------------------
    def _preparar(self, o, usar_rabbit):
        """Confere consumidores e filas vazias (condições equivalentes entre execuções)."""
        workers = o["esperar_consumidores"]
        if not usar_rabbit:
            return workers
        if workers is not None:
            limite = time.monotonic() + 90
            while True:
                fila = metricas.consultar_fila("pagamentos")
                if fila and fila["consumers"] == workers:
                    break
                if time.monotonic() > limite:
                    atual = fila["consumers"] if fila else "API indisponível"
                    raise CommandError(
                        f"Esperava {workers} worker(s) de pagamento, encontrei: {atual}."
                    )
                time.sleep(2)
        else:
            fila = metricas.consultar_fila("pagamentos")
            workers = fila["consumers"] if fila else None

        if not o["forcar"]:
            for nome, st in metricas.consultar_todas_as_filas().items():
                if st and (st["ready"] or st["unacked"]):
                    raise CommandError(
                        f"A fila '{nome}' não está vazia (ready={st['ready']}, unacked={st['unacked']}). "
                        "Aguarde esvaziar ou use --forcar."
                    )
        return workers

    def _aguardar(self, ids, o, usar_rabbit, t0):
        picos = {nome: 0 for nome in metricas.FILAS}
        limite = time.monotonic() + o["timeout"]
        proximo_log = 0
        while True:
            if usar_rabbit:
                for nome, st in metricas.consultar_todas_as_filas().items():
                    if st:
                        picos[nome] = max(picos[nome], st["ready"])
            pendentes = Compra.objects.filter(pk__in=ids).exclude(status__in=FINAIS).count()
            decorrido = (timezone.now() - t0).total_seconds()
            if decorrido >= proximo_log:
                self.stdout.write(
                    f"  [{decorrido:6.1f}s] pendentes={pendentes:<4} "
                    f"fila pagamentos ready={picos['pagamentos']} (pico)"
                )
                proximo_log += 10
            if pendentes == 0:
                return picos
            if time.monotonic() > limite:
                raise CommandError(f"Timeout: ainda há {pendentes} compra(s) pendente(s).")
            time.sleep(o["intervalo"])

    def _resumir(self, o, workers, resumo, t0, t_pub, picos, ids):
        qs = Compra.objects.filter(pk__in=ids)
        ult_pag = Pagamento.objects.filter(compra_id__in=ids).aggregate(m=Max("processado_em"))["m"]
        fim = qs.aggregate(m=Max("atualizado_em"))["m"] or timezone.now()
        t_pag = (ult_pag - t0).total_seconds() if ult_pag else None
        t_total = (fim - t0).total_seconds()
        return {
            "data": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            "workers_pagamento": workers if workers is not None else "",
            "solicitacoes": resumo["solicitadas"],
            "criadas": resumo["criadas"],
            "rejeitadas": resumo["rejeitadas"],
            "ingressos_por_compra": o["ingressos_por_compra"],
            "taxa_recusa": o["taxa_recusa"],
            "seg_pagamento": _faixa("pagamento"),
            "seg_ingressos": _faixa("ingressos"),
            "seg_notificacao": _faixa("notificacao"),
            "tempo_publicacao_s": round(t_pub, 2),
            "tempo_ultimo_pagamento_s": round(t_pag, 2) if t_pag is not None else "",
            "tempo_total_s": round(t_total, 2),
            "throughput_compras_min": round(len(ids) / t_total * 60, 2) if t_total > 0 else "",
            "pico_pagamentos_ready": picos["pagamentos"],
            "pico_ingressos_ready": picos["ingressos"],
            "pico_notificacoes_ready": picos["notificacoes"],
            "concluidas": qs.filter(status=S.CONCLUIDO).count(),
            "recusadas": qs.filter(status=S.PAGAMENTO_RECUSADO).count(),
            "erros": qs.filter(status=S.ERRO).count(),
            "integridade_ok": not integridade.verificar(),
        }

    def _gravar(self, caminho, linha):
        destino = Path(caminho)
        destino.parent.mkdir(parents=True, exist_ok=True)
        novo = not destino.exists() or destino.stat().st_size == 0
        with destino.open("a", newline="", encoding="utf-8") as f:
            escritor = csv.DictWriter(f, fieldnames=COLUNAS)
            if novo:
                escritor.writeheader()
            escritor.writerow(linha)

    def _imprimir(self, l):
        self.stdout.write(self.style.SUCCESS("\nResultado"))
        self.stdout.write(f"  Workers de pagamento ........ {l['workers_pagamento'] or '?'}")
        self.stdout.write(f"  Compras (concl./recus./erro)  {l['concluidas']}/{l['recusadas']}/{l['erros']}")
        self.stdout.write(f"  Até o último pagamento ...... {l['tempo_ultimo_pagamento_s']} s")
        self.stdout.write(f"  Até finalizar tudo .......... {l['tempo_total_s']} s")
        self.stdout.write(f"  Vazão ....................... {l['throughput_compras_min']} compras/min")
        self.stdout.write(
            f"  Pico de mensagens na fila ... pagamentos={l['pico_pagamentos_ready']} "
            f"ingressos={l['pico_ingressos_ready']} notificacoes={l['pico_notificacoes_ready']}"
        )
        self.stdout.write(f"  Integridade ................. {'OK' if l['integridade_ok'] else 'FALHOU'}")
