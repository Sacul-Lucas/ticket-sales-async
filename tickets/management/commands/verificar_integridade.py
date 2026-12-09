from django.core.management.base import BaseCommand, CommandError

from tickets import integridade
from tickets.models import Compra, Evento


class Command(BaseCommand):
    help = (
        "Verifica as invariantes do sistema: estoque correto e nunca negativo, "
        "sem ingressos/pagamentos/notificações duplicados e sem devolução dupla de reserva."
    )

    def handle(self, *args, **options):
        problemas = integridade.verificar()
        if problemas:
            for p in problemas:
                self.stderr.write(self.style.ERROR(f"  ✗ {p}"))
            raise CommandError(f"{len(problemas)} inconsistência(s) encontrada(s).")
        self.stdout.write(self.style.SUCCESS(
            f"Integridade OK ({Evento.objects.count()} evento(s), {Compra.objects.count()} compra(s))."
        ))
