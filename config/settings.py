"""Configurações do projeto Sistema de Venda de Ingressos."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Identificador de rastreabilidade (não interfere na lógica do sistema).
CHECKPOINT_MENSAGERIA = "ticket_queue"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-secret-key-troque-em-producao")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "tickets",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# --- Banco de dados (PostgreSQL) -------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "ingressos"),
        "USER": os.environ.get("POSTGRES_USER", "ingressos"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "ingressos"),
        "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
    }
}

# Apenas para rodar testes localmente sem PostgreSQL (USE_SQLITE=1).
# Os testes de concorrência real exigem PostgreSQL (select_for_update).
if os.environ.get("USE_SQLITE") == "1":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

LOGIN_URL = "/admin/login/"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- RabbitMQ / Celery ------------------------------------------------------
RABBITMQ_USER = os.environ.get("RABBITMQ_USER", "guest")
RABBITMQ_PASSWORD = os.environ.get("RABBITMQ_PASSWORD", "guest")
RABBITMQ_HOST = os.environ.get("RABBITMQ_HOST", "localhost")
RABBITMQ_PORT = os.environ.get("RABBITMQ_PORT", "5672")
# Porta da API do RabbitMQ Management (usada pelos scripts de medição).
RABBITMQ_MGMT_PORT = os.environ.get("RABBITMQ_MGMT_PORT", "15672")

# CELERY_BROKER_URL pode ser sobrescrita (ex.: memory:// em desenvolvimento local).
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL") or (
    f"amqp://{RABBITMQ_USER}:{RABBITMQ_PASSWORD}@{RABBITMQ_HOST}:{RABBITMQ_PORT}//"
)
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]

# Resultados ficam no PostgreSQL (modelos), não no backend do Celery.
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_TRACK_STARTED = True

# Confiabilidade: o ACK só é enviado depois que a tarefa termina. Se o worker
# morrer no meio (kill, queda), a mensagem não confirmada volta à fila.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True

# Distribuição justa entre workers: cada um reserva uma mensagem por vez.
CELERY_WORKER_PREFETCH_MULTIPLIER = 1

# Se o broker cair com mensagens em trânsito, o produtor tenta de novo.
CELERY_BROKER_TRANSPORT_OPTIONS = {"confirm_publish": True}

# --- Simulação das etapas (Fase 3) -------------------------------------------
def _float_env(nome, padrao):
    return float(os.environ.get(nome, padrao))


# Tempo simulado de cada etapa, em segundos (mínimo, máximo).
# Para testes de escalabilidade, use MIN = MAX (ex.: 7 e 7).
SIMULACAO_TEMPOS = {
    "pagamento": (_float_env("PAGAMENTO_SEGUNDOS_MIN", 5), _float_env("PAGAMENTO_SEGUNDOS_MAX", 10)),
    "ingressos": (_float_env("INGRESSOS_SEGUNDOS_MIN", 3), _float_env("INGRESSOS_SEGUNDOS_MAX", 5)),
    "notificacao": (_float_env("NOTIFICACAO_SEGUNDOS_MIN", 1), _float_env("NOTIFICACAO_SEGUNDOS_MAX", 2)),
}
# Probabilidade (0 a 1) de o pagamento ser aprovado quando não há resultado forçado.
PAGAMENTO_TAXA_APROVACAO = _float_env("PAGAMENTO_TAXA_APROVACAO", 0.8)
# Percentual (0 a 100) de falhas temporárias aleatórias em qualquer tarefa.
FALHA_SIMULADA_PERCENTUAL = _float_env("FALHA_SIMULADA_PERCENTUAL", 0)

# Tentativas automáticas: no máximo 3 novas tentativas, com intervalo
# crescente (backoff exponencial: 5s, 10s, 20s), limitado a TASK_RETRY_BACKOFF_MAX.
TASK_MAX_RETRIES = 3
TASK_RETRY_BACKOFF = int(_float_env("TASK_RETRY_BACKOFF", 5))
TASK_RETRY_BACKOFF_MAX = int(_float_env("TASK_RETRY_BACKOFF_MAX", 60))
