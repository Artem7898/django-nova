# Tracing

Import tracing helpers from `nova.core.tracing`:

```python
from nova.core.tracing import nova_span, trace_task


@trace_task(operation="calculate")
async def calculate_total(prices: list[int]) -> int:
    return sum(prices)


async def fetch_and_measure(fetch):
    with nova_span("article.fetch", component="service"):
        return await fetch()
```

Keep awaited work inside the span. The tracing decorators handle ordinary and
async functions. `nova_span()` can yield `None` when a tracer is unavailable;
check the yielded value before calling span methods directly.

The `tracing` extra installs the OpenTelemetry API. The `observability` extra also
installs SDK/exporter dependencies. Configure a provider and exporter in your
application if you want to collect spans; installing an extra alone does not
send telemetry.

Nova guards its own telemetry setup, recording, and teardown against ordinary
exceptions while retaining business results, exceptions, and cancellation.
Application calls made directly on a yielded span are outside those guards.
Provider failures derived directly from `BaseException` are not suppressed.

During a model save, a failed span attribute write leaves validation and
database errors intact. A successful insert or update remains successful,
even if recording its duration fails after the database write.

При сохранении модели сбой записи атрибутов трассировки не скрывает ошибки
валидации или базы данных. Если измерение длительности завершилось ошибкой
после успешной вставки или обновления, операция остаётся успешной.

Context bindings live in `nova.core.context`. They are local to the current
Python context; propagating data across processes or a network requires an
explicit transport. See [Context semantics](context.md) for nested restoration,
async task isolation, cancellation, and the logging bridge's boundaries.

See the [Core API](api/core.md) for the full signatures.

## Redis lifecycle logging

Nova logs client initialization and shutdown failures without the connection URL
or exception text. Asynchronous shutdown still raises the original exception so
callers can retry. Treat that exception as sensitive in application logs.

## Error data

Model save spans omit the primary key. Chunked migrations log only the actual
batch count. Update dashboards that read the `pk` attribute or parse the last
key in a progress message. Use a non-sensitive correlation ID when needed.

For ordinary exceptions Nova reports a built-in category in the span status and a
sanitized exception event without the original message or traceback. The caller
still receives the original exception. The categories are `TimeoutError`,
`OSError`, `ValueError`, `TypeError`, `LookupError`, `RuntimeError` and
`Exception`. Use these instead of matching custom class names. Task failure logs include the ID and
attempt count. During a retry or after final failure the asyncio backend
reports a built-in exception category in `TaskResult.error`. Starting another
attempt clears that field. For [validation errors](validation.md) wrapped by
Nova, read the Django or Pydantic field names and codes in `details`.
Do not forward raw validator messages, attributes, traceback locals or handler return
values to untrusted clients or exporters.

**Сведения об ошибках.** В трассировке сохранения модели больше нет
первичного ключа `pk`. При миграции в журнал попадает только фактическое
число строк в пакете. Обновите панели мониторинга и при необходимости
используйте безопасный идентификатор операции. Вместо имён произвольных
исключений в событиях и статусах трассировки используйте перечисленные
выше категории. Вызывающий код по-прежнему получает исходное исключение.

При повторной попытке и окончательном отказе
`TaskResult.error` содержит категорию ошибки без текста исключения. При запуске
новой попытки это поле очищается. Для ошибок Django и Pydantic, обработанных
Nova, используйте поля и коды из `details`. Исходные сообщения валидаторов,
атрибуты приложения, локальные
переменные из стека и результаты обработчиков могут содержать закрытые данные.

## Migrating Redis error handling

Catch `NovaCacheError` for Redis cache operations. Synchronous and asynchronous
commands now translate `RedisError` and `OSError` into fixed messages and
discard the client exception chain. Failed Redis generation reads or rotations
still raise `GenerationUnavailableError`. Stop parsing client messages or
checking `__cause__` for retry decisions. A lost reply does not prove that a
write failed. Keep generation writes single-attempt.

QuerySet cache and invalidation logs identify failed operations without
attaching client tracebacks. Monitor those events by operation. If you need
additional diagnostics, use access-controlled client instrumentation that
redacts connection strings and payloads.

## Переход на новую обработку ошибок Redis

При операциях с кэшем Redis перехватывайте `NovaCacheError`. Оба клиента
заменяют `RedisError` и `OSError` фиксированными сообщениями и исключают
цепочку ошибок клиента. Для сбоев чтения и смены поколения кэша сохраняется
`GenerationUnavailableError`. Уберите разбор текста ошибок и проверки
`__cause__` при выборе политики повторов. При потере ответа запись могла
состояться. Не повторяйте отдельную команду записи поколения.

В журналах QuerySet-кэша и инвалидации отслеживайте вид операции. Эти
сообщения больше не включают стек вызовов клиента. Дополнительную
диагностику клиента собирайте с ограниченным доступом, удаляя адреса
подключения и данные операций.

## Startup and task attempts

Nova waits for Django settings before requesting a tracer. Each execution
span describes one task attempt. A failed attempt has OpenTelemetry status
`ERROR` even if the queue schedules a retry. Use `task.status` to tell
`RETRYING` from `FAILED`. A later successful attempt has its own span.

Nova запрашивает трассировщик только после настройки Django. Каждый интервал
исполнения описывает одну попытку. При ошибке попытки OpenTelemetry получает
статус `ERROR`, даже если запланирован повтор. Атрибут `task.status`
различает `RETRYING` и `FAILED`. Для следующей успешной попытки создаётся
отдельный интервал.

Some OpenTelemetry adapters implement `set_status()` without exposing
a readable `span.status`. Nova remembers a handled failure for that span
and preserves `ERROR` when the attempt ends. A successful retry still
has its own outcome. This applies to failures Nova reports itself.

У некоторых адаптеров OpenTelemetry есть метод `set_status()`, но нет
доступного для чтения свойства `span.status`. Nova запоминает обработанную
ошибку в пределах конкретного интервала и сохраняет `ERROR` при завершении
попытки. Успешный повтор имеет собственный результат. Это правило относится
к ошибкам, которые отмечает сама Nova.

## Disabling Nova spans

Set `NOVA_TRACING_ENABLED = False` in Django settings to stop Nova from
acquiring tracers or exporting spans. This includes previously decorated sync
and async functions. Direct calls to OpenTelemetry by your application remain
independent. The default is `True`.

Установите `NOVA_TRACING_ENABLED = False` в настройках Django, чтобы Nova
перестала запрашивать трассировщики и создавать интервалы трассировки.
Настройка действует и для ранее декорированных синхронных и асинхронных
функций. Прямые вызовы OpenTelemetry в приложении продолжают работать.
Значение по умолчанию — `True`.
