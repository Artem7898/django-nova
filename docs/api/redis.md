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

## API

::: nova.redis.client
::: nova.redis.locks
::: nova.redis.rate_limiter
::: nova.redis.pubsub
