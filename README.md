# fila_orbita_7294

Sistema de Venda de Ingressos com Django, RabbitMQ e Celery.

Identificador do projeto: `fila_orbita_7294`

## Subindo o ambiente

```bash
cp .env.example .env
docker compose up --build
```

- Aplicação: http://localhost:8000
- RabbitMQ Management: http://localhost:15672 (guest / guest)

Criar superusuário:

```bash
docker compose exec web python manage.py createsuperuser
```

Escalar workers de pagamento:

```bash
docker compose up -d --scale worker_pagamentos=3
```

## Filas

| Fila | Responsabilidade | Worker |
|---|---|---|
| pagamentos | Processamento dos pagamentos | worker_pagamentos |
| ingressos | Emissão dos ingressos | worker_ingressos |
| notificacoes | Envio das confirmações | worker_notificacoes |
