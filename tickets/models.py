import uuid

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


class Evento(models.Model):
    class Status(models.TextChoices):
        ATIVO = "ATIVO", "Ativo"
        ENCERRADO = "ENCERRADO", "Encerrado"
        CANCELADO = "CANCELADO", "Cancelado"

    nome = models.CharField(max_length=200)
    descricao = models.TextField(blank=True)
    local = models.CharField(max_length=200)
    data_hora = models.DateTimeField("data e horário")
    valor_unitario = models.DecimalField(
        "valor unitário", max_digits=10, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    quantidade_total = models.PositiveIntegerField("quantidade total")
    quantidade_disponivel = models.PositiveIntegerField("quantidade disponível")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ATIVO)

    class Meta:
        ordering = ["data_hora"]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantidade_disponivel__gte=0),
                name="evento_disponivel_nao_negativo",
            ),
            models.CheckConstraint(
                condition=Q(quantidade_disponivel__lte=F("quantidade_total")),
                name="evento_disponivel_lte_total",
            ),
        ]

    def __str__(self):
        return self.nome

    @property
    def quantidade_vendida(self):
        """Ingressos reservados/vendidos (total - disponíveis)."""
        return self.quantidade_total - self.quantidade_disponivel


class Compra(models.Model):
    class Status(models.TextChoices):
        AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO", "Aguardando pagamento"
        PROCESSANDO_PAGAMENTO = "PROCESSANDO_PAGAMENTO", "Processando pagamento"
        PAGAMENTO_APROVADO = "PAGAMENTO_APROVADO", "Pagamento aprovado"
        PAGAMENTO_RECUSADO = "PAGAMENTO_RECUSADO", "Pagamento recusado"
        EMITINDO_INGRESSOS = "EMITINDO_INGRESSOS", "Emitindo ingressos"
        AGUARDANDO_NOTIFICACAO = "AGUARDANDO_NOTIFICACAO", "Aguardando notificação"
        CONCLUIDO = "CONCLUIDO", "Concluído"
        ERRO = "ERRO", "Erro"

    nome_cliente = models.CharField("nome completo", max_length=200)
    email = models.EmailField("e-mail")
    # PROTECT: não é possível excluir um evento que já tenha compras.
    evento = models.ForeignKey(Evento, on_delete=models.PROTECT, related_name="compras")
    quantidade = models.PositiveIntegerField()
    valor_total = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.AGUARDANDO_PAGAMENTO,
        db_index=True,
    )
    # Flags de idempotência (usadas nas tarefas da Fase 3).
    pagamento_processado = models.BooleanField(default=False)
    reserva_devolvida = models.BooleanField(default=False)
    tentativas = models.PositiveIntegerField(default=0)
    ultimo_erro = models.TextField(blank=True)

    # --- Simulação controlada (somente para demonstração) -------------------
    # Força o resultado do pagamento (vazio = sorteio pela taxa de aprovação).
    simular_resultado = models.CharField(
        max_length=10, blank=True, default="",
        choices=[("", "Automático"), ("APROVADO", "Forçar aprovado"), ("RECUSADO", "Forçar recusado")],
    )
    # Número de falhas temporárias a provocar antes de a tarefa funcionar.
    # 0 = nenhuma; 1 a 3 = recupera via retries; 4 ou mais = esgota as 3 tentativas -> ERRO.
    simular_falhas = models.PositiveSmallIntegerField(default=0)
    # Etapa afetada pelas falhas simuladas (vazio = todas).
    simular_falha_etapa = models.CharField(
        max_length=15, blank=True, default="",
        choices=[("", "Todas"), ("pagamentos", "Pagamentos"),
                 ("ingressos", "Ingressos"), ("notificacoes", "Notificações")],
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-criado_em"]
        constraints = [
            models.CheckConstraint(condition=Q(quantidade__gte=1), name="compra_quantidade_positiva"),
        ]

    def __str__(self):
        return f"Compra #{self.pk} - {self.nome_cliente}"


class Pagamento(models.Model):
    class Resultado(models.TextChoices):
        APROVADO = "APROVADO", "Aprovado"
        RECUSADO = "RECUSADO", "Recusado"

    # OneToOne => impossível registrar dois pagamentos para a mesma compra.
    compra = models.OneToOneField(Compra, on_delete=models.CASCADE, related_name="pagamento")
    resultado = models.CharField(max_length=10, choices=Resultado.choices)
    processado_em = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Pagamento {self.resultado} (compra #{self.compra_id})"


class Ingresso(models.Model):
    class Status(models.TextChoices):
        VALIDO = "VALIDO", "Válido"
        UTILIZADO = "UTILIZADO", "Utilizado"
        CANCELADO = "CANCELADO", "Cancelado"

    codigo = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    compra = models.ForeignKey(Compra, on_delete=models.CASCADE, related_name="ingressos")
    evento = models.ForeignKey(Evento, on_delete=models.PROTECT, related_name="ingressos")
    nome_cliente = models.CharField(max_length=200)
    # Número do ingresso dentro da compra (1..quantidade): garante que um
    # reprocessamento não duplique ingressos.
    numero = models.PositiveIntegerField()
    data_emissao = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.VALIDO)

    class Meta:
        ordering = ["compra_id", "numero"]
        constraints = [
            models.UniqueConstraint(fields=["compra", "numero"], name="ingresso_unico_por_compra"),
        ]

    def __str__(self):
        return f"Ingresso {self.codigo}"


class Notificacao(models.Model):
    class StatusEnvio(models.TextChoices):
        ENVIADO = "ENVIADO", "Enviado"
        FALHA = "FALHA", "Falha"

    compra = models.OneToOneField(Compra, on_delete=models.CASCADE, related_name="notificacao")
    destinatario = models.EmailField()
    mensagem = models.TextField()
    data = models.DateTimeField(auto_now_add=True)
    status_envio = models.CharField(max_length=10, choices=StatusEnvio.choices)

    def __str__(self):
        return f"Notificação compra #{self.compra_id}"


class LogErro(models.Model):
    tarefa = models.CharField(max_length=100)
    compra = models.ForeignKey(Compra, null=True, blank=True, on_delete=models.SET_NULL, related_name="erros")
    mensagem = models.TextField()
    traceback = models.TextField(blank=True)
    data = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data"]

    def __str__(self):
        return f"{self.tarefa}: {self.mensagem[:60]}"
