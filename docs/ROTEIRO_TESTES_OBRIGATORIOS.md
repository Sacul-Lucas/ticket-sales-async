# Roteiro dos testes obrigatórios (apresentação)

Preparação (uma vez):

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

1. Entre em http://localhost:8000/admin/ com o superusuário.
2. Cadastre um evento com estoque 200 em http://localhost:8000/eventos/novo/.
3. Deixe abertas três abas: o **painel** (`/painel/`), o **RabbitMQ Management** (http://localhost:15672, usuário e senha `guest`, aba *Queues*) e um terminal com `docker compose logs -f --tail=20 worker_pagamentos worker_ingressos worker_notificacoes`.

Entre os testes, confira a consistência com:

```bash
docker compose exec web python manage.py verificar_integridade
```

Os campos **[Demo]** do formulário de compra (`/`) só aparecem para usuários staff logados.

| # | Teste | Resultado esperado |
|---|---|---|
| 1 | Compra com pagamento aprovado | Compra concluída e ingressos emitidos |
| 2 | Compra com pagamento recusado | Reserva liberada |
| 3 | Worker desligado | Acúmulo de mensagens na fila |
| 4 | Worker reiniciado | Processamento das mensagens pendentes |
| 5 | Interrupção abrupta de worker | Recuperação das tarefas não confirmadas |
| 6 | Múltiplos consumidores | Distribuição das tarefas |
| 7 | Pico de demanda | Acúmulo e consumo das mensagens |
| 8 | Falha temporária | Novas tentativas automáticas |
| 9 | Compras simultâneas | Respeito à disponibilidade |
| 10 | Reprocessamento de tarefas | Ausência de registros duplicados |
| 11 | Comunicação assíncrona | Resposta HTTP sem aguardar o processamento |

---

## 1. Compra com pagamento aprovado

1. Em `/`, preencha nome, e-mail, evento e quantidade 2. No campo **[Demo] Resultado do pagamento** escolha *Forçar aprovado*.
2. Você é levado a `/compras/<id>/`. A barra de etapas avança sozinha: pagamento (5–10 s), emissão (3–5 s) e notificação.
3. Resultado: status **Concluído** e os 2 códigos de ingresso aparecem na página.

Mostre também a fila `ingressos` e `notificacoes` recebendo a mensagem de cada etapa, e `/admin/` com o `Pagamento`, os `Ingresso`s e a `Notificacao` registrados.

## 2. Compra com pagamento recusado

1. Anote a disponibilidade do evento em `/eventos/`.
2. Faça uma compra de 3 ingressos com **Forçar recusado**.
3. Logo após a compra a disponibilidade cai em 3 (reserva). Quando o pagamento termina, o status vai para **Pagamento recusado** e a disponibilidade **volta ao valor inicial**. Nenhuma tarefa é publicada nas filas `ingressos` e `notificacoes`.

## 3. Worker desligado

```bash
docker compose stop worker_pagamentos
```

No simulador (`/simulador/`) gere **10** solicitações. No painel as compras ficam em *Aguardando pagamento*. No RabbitMQ Management, a fila `pagamentos` mostra **Ready = 10** e **Consumers = 0**.

## 4. Worker reiniciado

```bash
docker compose start worker_pagamentos
```

O worker conecta, **Consumers** volta a 1, *Ready* cai a cada 5–10 s e as compras avançam até *Concluído* (ou *Recusado*).

## 5. Interrupção abrupta de worker

1. Gere 3 compras (formulário ou simulador).
2. Assim que uma estiver em *Processando pagamento* (2 a 3 s depois), mate o worker sem aviso:

   ```bash
   docker compose kill worker_pagamentos
   ```

3. No RabbitMQ Management, a mensagem que estava em *Unacked* **volta para Ready**: ela não tinha recebido ACK (`acks_late`).
4. Se o container não subir sozinho (confira com `docker compose ps`; a política `restart: unless-stopped` pode reiniciá-lo), inicie-o:

   ```bash
   docker compose start worker_pagamentos
   ```

5. A tarefa é reentregue e a compra termina normalmente. Confirme que não há duplicidade: `verificar_integridade` e uma única linha de `Pagamento` por compra em `/admin/`.

## 6. Múltiplos consumidores

```bash
docker compose up -d --scale worker_pagamentos=3 worker_pagamentos
```

Gere **50** solicitações. Nos logs, os nomes dos workers mudam (`pag@<id-do-container>`), e no RabbitMQ Management, em *Queues → pagamentos → Consumers*, aparecem 3 consumidores, cada um com sua taxa de entrega.

## 7. Pico de demanda

Com o evento de estoque 200, gere **100** solicitações no simulador. No RabbitMQ Management, observe o gráfico *Queued messages* da fila `pagamentos` subir ao máximo e depois descer conforme os workers consomem. No painel, os contadores de pendentes diminuem e os de concluídos aumentam.

## 8. Falha temporária (novas tentativas automáticas)

1. Faça uma compra com **[Demo] Falhas temporárias = 2** e **Etapa que falha = Pagamentos**.
2. Nos logs do worker aparecem as mensagens *nova tentativa* (intervalos de 5 s e 10 s), a página da compra mostra "(nova tentativa N)" e o painel exibe a coluna *Tent.*
3. Na terceira execução a tarefa funciona e a compra conclui. Em `/admin/` os erros ficam registrados em **Logs de erro**.
4. Variação, esgotando as tentativas: **Falhas temporárias = 4**. Após as 3 novas tentativas a compra vai para **Erro** e a reserva volta ao evento.

## 9. Compras simultâneas

A criação de várias compras *ao mesmo tempo* é feita com threads e uma conexão por thread:

```bash
docker compose exec web python manage.py compras_simultaneas --estoque 10 --threads 50
```

Saída esperada: **10 compras aceitas e 40 rejeitadas**, disponibilidade final 0 (nunca negativa) e *Estoque respeitado e integridade OK*. O mesmo cenário existe como teste automatizado (roda no PostgreSQL do Docker):

```bash
docker compose exec web python manage.py test tickets.tests.ConcorrenciaTests tickets.test_fase5.ComprasSimultaneasComandoTests
```

O simulador (`/simulador/`) cria as compras em sequência dentro de uma única requisição; para concorrência de verdade use o comando acima.

## 10. Reprocessamento de tarefas

Escolha uma compra concluída (por exemplo a de número 1) e republique cada etapa 3 vezes:

```bash
for etapa in pagamentos ingressos notificacoes; do
  docker compose exec web python manage.py reenfileirar_tarefa --compra 1 --etapa $etapa --vezes 3
done
docker compose exec web python manage.py shell -c "from tickets.models import *; c=Compra.objects.get(pk=1); print('pagamentos', Pagamento.objects.filter(compra=c).count(), 'ingressos', c.ingressos.count(), 'notificacoes', Notificacao.objects.filter(compra=c).count(), 'status', c.status)"
docker compose exec web python manage.py verificar_integridade
```

Os workers recebem as mensagens repetidas, mas respondem *ignorada* (nos logs). A contagem continua **1 pagamento, N ingressos, 1 notificação**, o status segue *Concluído* e a integridade fica OK. Faça o mesmo com uma compra *recusada* para mostrar que a reserva não é devolvida duas vezes.

## 11. Comunicação assíncrona

Pelo navegador: DevTools (F12) → *Network*, faça uma compra e veja o `POST /` responder **302** em milissegundos enquanto o pagamento ainda leva 5 a 10 s.

Pelo terminal:

```bash
curl -s -c /tmp/cj -o /dev/null http://localhost:8000/
TOKEN=$(grep csrftoken /tmp/cj | awk '{print $7}')
curl -s -b /tmp/cj -o /dev/null -w "HTTP %{http_code} em %{time_total}s -> %{redirect_url}\n" \
  -X POST http://localhost:8000/ -H "Referer: http://localhost:8000/" \
  -d "csrfmiddlewaretoken=$TOKEN&nome_cliente=Ana+Souza&email=ana@x.com&evento=1&quantidade=2"
curl -s http://localhost:8000/api/compras/<id>/status/
```

A resposta é um `302` imediato para `/compras/<id>/`, e a consulta seguinte mostra o status ainda em andamento.

---

## Evidências sugeridas para a apresentação

Para cada teste, guarde uma captura do **painel**, do **RabbitMQ Management** (filas e consumidores) e dos **logs dos workers**, e anote o resultado da última execução de `verificar_integridade`.
