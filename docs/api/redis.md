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

## API

::: nova.redis.client
::: nova.redis.locks
::: nova.redis.rate_limiter
::: nova.redis.pubsub
