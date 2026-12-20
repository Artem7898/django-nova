# Background tasks

The default task backend executes async functions in the current process.
Start the shared engine during application startup and stop it during shutdown.
Both methods are coroutines and must be awaited.

```python
import asyncio

from nova import nova_task
from nova.tasks.engine import get_engine


async def main() -> None:
    engine = get_engine()
    completed = asyncio.Event()

    @nova_task(name="demo.greet")
    async def greet(person: str) -> None:
        print(f"Hello, {person}!")
        completed.set()

    await engine.start()
    try:
        task_id = await greet("Nova")
        print(f"Submitted: {task_id}")
        await asyncio.wait_for(completed.wait(), timeout=5)
    finally:
        await engine.stop()


if __name__ == "__main__":
    asyncio.run(main())
```

Awaiting `greet()` submits the task and returns its ID. It does not wait for the
function's business result. The decorator uses `get_engine()`, so starting an
unrelated `NovaTaskEngine()` instance does not start the decorator's engine.
`engine.get_status(task_id)` exposes the current result/status when available.

On a `@nova_task()` call, `delay`, `max_retries` and `retry_delay` are scheduling
options unless the handler explicitly accepts that name as a keyword. For
example, with `async def deliver(*, delay: str)`, the call
`await deliver(delay="overnight", max_retries=1)` passes `"overnight"` to the
handler and allows one retry. A positional-only parameter or `**kwargs` alone
leaves the option available for scheduling. Direct `engine.submit()` calls
always treat all three names as scheduling options.

При вызове `@nova_task()` параметры `delay`, `max_retries` и `retry_delay`
управляют планированием, если обработчик явно не принимает одноимённый аргумент
по имени. Например, для `async def deliver(*, delay: str)` вызов
`await deliver(delay="overnight", max_retries=1)` передаст обработчику
`"overnight"` и разрешит один повтор. Параметр только для позиционной передачи
или один лишь `**kwargs` сохраняет действие настройки. При прямом вызове
`engine.submit()` все три имени всегда управляют планированием.

A decorated handler can receive `self` and `func` through `**kwargs`.
When Python cannot inspect a callable's signature, `delay`, `max_retries`
and `retry_delay` remain scheduling options. Set `max_concurrent` to a
positive integer. The asyncio backend rejects booleans and floats at
construction, before any job can be accepted.

Обработчик с декоратором может получить `self` и `func` через `**kwargs`.
Если Python не может прочитать сигнатуру, `delay`, `max_retries` и
`retry_delay` остаются настройками очереди. Для `max_concurrent` задайте
положительное целое число. Бэкенд asyncio отклоняет логические значения
и числа с плавающей точкой при создании, до приёма заданий.

The default backend accepts work before startup. While `stop()` drains accepted
work, `submit()` and `start()` raise `RuntimeError`. Concurrent calls to `stop()`
share the drain. Once it finishes, you can start the same backend again, even in
a new event loop. Completed results survive a backend restart until eviction or expiry.

The asyncio backend checks scheduling options before reserving a slot or
publishing a job. Set `max_retries` to a non-negative integer. Both `delay` and
`retry_delay` accept finite, non-negative seconds as an `int` or `float`.
Booleans and other unsupported types raise `TypeError`. Out-of-range values
raise `ValueError`. If an initial or retry wait raises an ordinary exception,
the job ends as `FAILED`. The wait adds no attempt and the worker stays available.

Бэкенд asyncio проверяет параметры планирования до резервирования места
и постановки задания в очередь. Укажите для `max_retries` целое неотрицательное
число, а для `delay` и `retry_delay` — конечное неотрицательное число секунд
типа `int` или `float`. Логические значения и другие неподдерживаемые типы
вызывают `TypeError`, выход за допустимый диапазон — `ValueError`. Если при
ожидании запуска или повтора возникнет обычное исключение, задание завершится
со статусом `FAILED`. Ожидание не добавляет попытку, воркер остаётся доступен.

A handler that raises `asyncio.CancelledError` or cancels its own task ends with
status `CANCELLED` and a completion timestamp. Cancellation does not trigger a
retry or stop the worker. Cancellation during the initial delay counts as zero
attempts. To bound how long shutdown blocks your caller, use
`await asyncio.wait_for(engine.stop(), timeout=5)`. A timeout leaves the backend
draining accepted work. You can await `stop()` again to observe completion.

Only handler failures enter the retry policy. Ordinary errors from tracing
attributes cannot trigger a retry, kill a worker or hide an accepted task ID.
Handlers should still be idempotent when using retries, because a handler can
raise after performing an external side effect.

Each worker starts with an empty Python context. Each attempt calls the handler
and awaits its coroutine in a separate task. A synchronous wrapper can set a
`ContextVar` for that coroutine. Retries and other jobs do not inherit the
binding. Pass any needed [request metadata](context.md) explicitly in the payload.

Каждый воркер начинает работу с пустым контекстом Python. Для каждой попытки
отдельная задача вызывает обработчик и ожидает его корутину. Корутине доступны
значения `ContextVar`, заданные синхронной обёрткой. Повторные попытки и другие
задания их не наследуют. Передавайте нужные [данные запроса](context.md)
явно в аргументах.

The event in this example is process-local synchronization. It is not a durable
completion protocol. The default backend does not provide persistence across
process restarts; shutdown, retries, and failure handling must match your
application's needs. Installing the `tasks` extra does not create an external
worker. Blocking work should not run directly on the event loop.

The [dogfooding demo](quickstart.md) checks submission and completion separately.

## Queue and result limits

`AsyncioBackend` and the default `NovaTaskEngine` now apply these limits per
backend instance. Previously all three were unlimited.

| Option | Default | Effect |
| --- | ---: | --- |
| `max_pending` | 1000 | Counts queued, delayed, running and retrying jobs. At capacity, `submit()` raises `asyncio.QueueFull` before accepting the job. |
| `max_results` | 1000 | Keeps the most recently completed results, evicting the oldest first. |
| `result_ttl` | 3600 | Expires a result one hour after completion. The unit is seconds. |

Expiry is checked on submission, completion and lookup. `get_status()` returns
`None` for evicted and expired jobs. Set positive integer counts and a positive
finite lifetime when constructing the engine. Set any option to `None` to disable
that limit independently. To restore the previous behavior for your own engine,
use `NovaTaskEngine(max_pending=None, max_results=None, result_ttl=None)`.
Unlimited queues and results can exhaust memory.

An idle worker releases its references to the previous job's arguments and
result before waiting for more work. Its completion callback starts with an
empty context. A result can still keep its inputs alive until eviction if the
handler returns them. Application references can outlive the result TTL.

## Лимиты очереди и результатов

Раньше все три ограничения были отключены. Теперь для каждого экземпляра
`AsyncioBackend`, в том числе в стандартном `NovaTaskEngine`, действуют лимиты.

| Параметр | По умолчанию | Действие |
| --- | ---: | --- |
| `max_pending` | 1000 | Учитывает задачи в очереди, отложенные, выполняющиеся и ожидающие повтора. При достижении лимита `submit()` отклоняет новую задачу с исключением `asyncio.QueueFull`. |
| `max_results` | 1000 | Сохраняет последние результаты по времени завершения. Первыми удаляются самые старые. |
| `result_ttl` | 3600 | Задаёт срок хранения в секундах. По умолчанию результат доступен в течение часа после завершения задачи. |

Срок хранения проверяется при отправке и завершении задачи, а также при чтении
результата. После удаления или истечения срока `get_status()` возвращает `None`.
Для количества задач и результатов указывайте положительные целые числа, для
срока хранения — конечное положительное число. Каждый лимит можно отключить
отдельно значением `None`. Чтобы вернуть прежнее поведение для своего экземпляра,
используйте `NovaTaskEngine(max_pending=None, max_results=None, result_ttl=None)`.
Без ограничений очередь и результаты могут исчерпать память.

Перед ожиданием следующего задания воркер освобождает свои ссылки на аргументы
и результат предыдущего. Функция завершения воркера получает пустой контекст.
Если обработчик вернул входные данные, они могут храниться вместе с результатом
до его удаления. Приложение может сохранять собственные ссылки и после истечения
срока хранения.

## Handling task failures

For the built-in asyncio backend, use `status` and `attempts` to track retries.
During `RETRYING` and `FAILED`, `TaskResult.error` contains one category from
`TimeoutError`, `OSError`, `ValueError`, `TypeError`, `LookupError`,
`RuntimeError` or `Exception`. The next attempt clears it. On success or
cancellation it is `None`, including after a retry. Remove any code that parses
exception messages. Use the task ID to correlate diagnostics. The handler's
return value remains application data and can be sensitive.

For tracing, the asyncio backend reads the callable's `__name__` once on
submission and reuses it on all attempts. A missing or invalid name or an
ordinary exception during lookup gives the trace name `unknown`. The task
can still run.

If a logging handler raises an ordinary exception while reporting a retry or
final failure, the worker continues processing the queue. The log entry can be
lost. The retry policy and task status stay unchanged.

## Обработка ошибок задач

В стандартном бэкенде asyncio отслеживайте повторы по `status` и `attempts`.
В состояниях `RETRYING` и `FAILED` поле `TaskResult.error` содержит одну из
категорий `TimeoutError`, `OSError`, `ValueError`, `TypeError`, `LookupError`,
`RuntimeError` или `Exception`. Новая попытка очищает поле. После успешного
выполнения или отмены в нём будет `None`, в том числе после повтора. Удалите
разбор текста исключений и связывайте диагностические записи по ID задачи.
Результат, который возвращает сам обработчик, может содержать закрытые данные.

Для трассировки бэкенд asyncio читает `__name__` обработчика один раз при
отправке и использует это имя для всех попыток. Если имя отсутствует,
некорректно или при чтении возникло обычное исключение, в трассировку попадёт
`unknown`. Задание по-прежнему выполняется.

Если при записи о повторе или окончательном отказе обработчик журнала
выбрасывает обычное исключение, воркер продолжает обрабатывать очередь.
Запись может потеряться. Правила повтора и статус задачи сохраняются.

## API

::: nova.tasks.engine

::: nova.tasks.decorators
