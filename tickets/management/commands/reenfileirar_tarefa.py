from django.core.management.base import BaseCommand, CommandError

from tickets import services
from tickets.models import Compra

# etapa -> nome da função em services (resolvida na hora de executar)
PUBLICADORES = {
    "pagamentos": "publicar_pagamento",
    "ingressos": "publicar_emissao",
    "notificacoes": "publicar_notificacao",
}


class Command(BaseCommand):
    help = (
        "Publica novamente (uma ou mais vezes) a tarefa de uma etapa para uma compra. "
        "Serve para demonstrar o reprocessamento: as tarefas são idempotentes, então "
        "nada deve ser duplicado."
    )

    def add_arguments(self, parser):
        parser.add_argument("--compra", type=int, required=True)
        parser.add_argument("--etapa", choices=sorted(PUBLICADORES), required=True)
        parser.add_argument("--vezes", type=int, default=1)

    def handle(self, *args, **opts):
        if not Compra.objects.filter(pk=opts["compra"]).exists():
            raise CommandError(f"Compra #{opts['compra']} não existe.")
        if opts["vezes"] < 1:
            raise CommandError("--vezes deve ser pelo menos 1.")
        publicar = getattr(services, PUBLICADORES[opts["etapa"]])
        for _ in range(opts["vezes"]):
            publicar(opts["compra"])
        self.stdout.write(self.style.SUCCESS(
            f"Tarefa da etapa '{opts['etapa']}' publicada {opts['vezes']}x para a compra #{opts['compra']}. "
            "Depois rode: python manage.py verificar_integridade"
        ))
