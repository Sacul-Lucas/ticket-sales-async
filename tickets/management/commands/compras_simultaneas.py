import threading
from concurrent.futures import ThreadPoolExecutor

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from tickets import integridade, metricas, services
from tickets.models import Evento


class Command(BaseCommand):
    help = (
        "Dispara compras realmente simultâneas (várias threads, cada uma com sua conexão) "
        "contra o mesmo evento, para demonstrar que o estoque é respeitado."
    )

    def add_arguments(self, parser):
        parser.add_argument("--evento", type=int, help="ID de um evento existente.")
        parser.add_argument("--estoque", type=int, help="Cria um evento novo com este estoque.")
        parser.add_argument("--threads", type=int, default=50)
        parser.add_argument("--ingressos", type=int, default=1, help="Ingressos por compra.")

    def handle(self, *args, **opts):
        if bool(opts["evento"]) == bool(opts["estoque"]):
            raise CommandError("Informe --evento OU --estoque.")
        if opts["estoque"]:
            evento = metricas.criar_evento_de_teste("Teste de concorrência", opts["estoque"])
        else:
            evento = Evento.objects.filter(pk=opts["evento"]).first()
            if evento is None:
                raise CommandError(f"Evento #{opts['evento']} não existe.")

        n, qtd = opts["threads"], opts["ingressos"]
        estoque_inicial = evento.quantidade_disponivel
        largada = threading.Barrier(n)  # todas as threads começam no mesmo instante

        def comprar(i):
            try:
                largada.wait(timeout=30)
                services.criar_compra(f"Cliente Concorrente {i:03d}", f"conc{i:03d}@teste.local", evento.pk, qtd)
                return "ok"
            except services.ErroCompra:
                return "sem_estoque"
            finally:
                connections.close_all()  # cada thread tem sua conexão com o banco

        with ThreadPoolExecutor(max_workers=n) as pool:
            resultados = list(pool.map(comprar, range(1, n + 1)))

        ok = resultados.count("ok")
        rejeitadas = resultados.count("sem_estoque")
        evento.refresh_from_db()
        esperado_ok = min(n, estoque_inicial // qtd)

        self.stdout.write(
            f"Evento #{evento.pk}: estoque inicial {estoque_inicial}, {n} tentativas simultâneas "
            f"de {qtd} ingresso(s)."
        )
        self.stdout.write(f"Compras aceitas: {ok} (esperado: {esperado_ok}) · rejeitadas: {rejeitadas}")
        self.stdout.write(f"Disponibilidade final: {evento.quantidade_disponivel}")

        problemas = integridade.verificar()
        if ok != esperado_ok or evento.quantidade_disponivel < 0 or problemas:
            for p in problemas:
                self.stderr.write(self.style.ERROR(f"  ✗ {p}"))
            raise CommandError("Violação de consistência detectada.")
        self.stdout.write(self.style.SUCCESS("Estoque respeitado e integridade OK."))
