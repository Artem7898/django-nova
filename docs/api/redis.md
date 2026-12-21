# Redis API

## Binary cache values

Nova creates synchronous and asynchronous Redis clients in binary mode. It
ignores the `decode_responses` query option in both `NOVA_REDIS_URL` and the
deprecated cache backend `url=` argument. Some redis-py versions treat even
`decode_responses=False` as a request for text, which makes valid cache entries
look like misses. For an injected `client=`, configure binary replies yourself
and omit this option from the URL. Nova leaves that client unchanged.

## Двоичные значения кэша

Nova создаёт синхронные и асинхронные клиенты Redis в двоичном режиме.
Параметр запроса `decode_responses` игнорируется и в `NOVA_REDIS_URL`, и в
устаревшем аргументе `url=` бэкенда кэша. Некоторые версии redis-py даже при
`decode_responses=False` возвращают текст, поэтому кэш считает запись
отсутствующей. При передаче своего клиента через `client=` настройте получение
байтов самостоятельно и уберите этот параметр из URL. Nova сохраняет настройки
переданного клиента.

## Health checks

`NOVA_REDIS_HEALTH_CHECK_INTERVAL` sets the idle interval in seconds before
redis-py checks a connection on its next use. The default `0` disables these
checks. Nova applies the setting to shared and independent pools in both
synchronous and asynchronous code. A `health_check_interval` in the URL takes
precedence.

## Проверка соединений

`NOVA_REDIS_HEALTH_CHECK_INTERVAL` задаёт время простоя в секундах, после
которого redis-py проверит соединение при следующем обращении. По умолчанию
проверка отключена (`0`). Настройка распространяется на общие и отдельные пулы
для синхронного и асинхронного кода. Параметр `health_check_interval` в URL
имеет приоритет.

## Pool ownership and shutdown

After requests have drained, call `close_redis_clients()` for the synchronous
singleton and `await aclose_redis_clients()` for the asynchronous one, on the
event loop that used it. Import both from `nova.redis.client`. Each helper
closes the client and disconnects the shared pool Nova created, even if a
cache backend still holds the client. Discard those backends at shutdown.
A later call to a client factory creates a new singleton.

A backend with its own `url=` or `client=` is outside this lifecycle. For
explicit control, inject a client and close it and any pool you own at
shutdown. With `set_sync_redis_client()` or `set_async_redis_client()`, Nova
calls the injected client's close method and respects its pool ownership.
Replacing or resetting a reference alone does no cleanup. Close the current
client before replacing it. A failed asynchronous close can be retried.

## Завершение работы и владение пулами

После завершения запросов вызовите `close_redis_clients()` для общего
синхронного клиента и `await aclose_redis_clients()` для асинхронного,
в том же цикле событий, где он работал. Обе функции доступны в
`nova.redis.client`. Каждая закрывает клиент и соединения созданного Nova
общего пула, даже если бэкенд кэша ещё хранит ссылку на клиент. Завершите
работу с этими бэкендами. При следующем запросе клиента Nova создаст новый.

Для бэкендов со своим `url=` или `client=` эти функции не применяются.
Чтобы управлять ресурсами самостоятельно, передайте клиент и в конце работы
закройте его и принадлежащий вам пул. Для клиента, заданного через
`set_sync_redis_client()` или `set_async_redis_client()`, Nova вызывает метод
закрытия клиента. Сам клиент решает, закрывать ли пул. Замена или сброс ссылки
не закрывает соединения. До замены закройте текущий клиент. При ошибке
асинхронного закрытия вызов можно повторить.

Concurrent first calls to a shared factory return one client per mode
(sync or async) in each process. Wait for outstanding operations before
shutdown. Keep the async client on the event loop that owns its connections.

При одновременном первом обращении из разных потоков фабрика возвращает
один общий клиент каждого вида на процесс. Перед закрытием дождитесь
завершения операций. Используйте асинхронный клиент в том цикле событий,
где открыты его соединения.

For a client registered with `set_async_redis_client()`, Nova prefers
`aclose()`. With redis-py 5.0.0 it awaits the older asynchronous
`close()` method. The client closes its own connections. If you passed
a separate pool to the client, disconnect that pool yourself after use.

Для клиента, переданного в `set_async_redis_client()`, Nova в первую
очередь вызывает `aclose()`. В redis-py 5.0.0 Nova дожидается завершения
асинхронного метода `close()`. Клиент закрывает собственные соединения.
Если вы передали клиенту отдельный пул, отключите его после использования.

## API

::: nova.redis.client
::: nova.redis.locks
::: nova.redis.rate_limiter
::: nova.redis.pubsub
