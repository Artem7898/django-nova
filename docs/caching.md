# QuerySet caching

This page describes the development checkout. The distributed generation,
relation-dependency, and ownership guarantees added after v0.6.2 must be present
in the installed source before relying on them. Check the changelog for your
release.

## Enable and connect

Set `cache_enabled=True` in the model's `NovaConfig`. Nova's app configuration
connects invalidation for enabled models at Django startup. The default
`QuerySetCache` and `get_default_cache()` share the default process-local state.

Prefer creating caches after `django.setup()`. A default handle created
before configuration uses temporary in-memory state. Once Django settings
are available, its next access uses the configured shared cache. Temporary
entries are discarded. An explicit backend or per-instance TTL stays in effect.

Создавайте кэш после `django.setup()`. До настройки Django общий кэш
временно хранит данные в памяти. При первом обращении после настройки
ранее созданный объект использует настроенный общий кэш. Временные записи
не переносятся. Явно переданный бэкенд и индивидуальный TTL сохраняются.

### Migrating default caches

Before upgrading, check the Django settings below. Both `get_default_cache()`
and `QuerySetCache()` now apply them when initializing the shared cache.
Restart every reader and writer after changing settings.

```python
NOVA_CACHE_BACKEND = "memory"
NOVA_CACHE_TTL = 300
NOVA_CACHE_MAXSIZE = 1000
```

These values preserve the previous QuerySet defaults. A flat setting overrides
the corresponding legacy `NOVA["CACHE_BACKEND"]` or `NOVA["CACHE_TTL"]`.
The limit controls memory entries or the local dependency index for other
backends. The TTL is in seconds. The instance filling a miss can override it
with `QuerySetCache(ttl=30)`. A hit keeps its initial deadline. An explicitly
supplied backend uses its own state and a 300-second QuerySet TTL unless overridden.

Supported names are `memory`, `null`, `redis`, `memcached` and `django`.
The null backend stores data locally. QuerySetCache wrappers sharing one null
backend share the deadline set by the wrapper that filled each entry.
Redis uses `NOVA_REDIS_URL`. Memcached uses its default local server.
The Django adapter delegates serialization and clearing to the default Django
cache. Use an isolated, trusted store for that adapter. Supply a backend
explicitly for custom servers or namespaces.

With `NOVA_CACHE_BACKEND = "django"`, QuerySet invalidation is process-local.
Each initialization of the default cache uses a fresh result namespace.
Resetting the default leaves unrelated alias entries intact. Old results
expire according to their TTL. For cross-process invalidation use the native
Redis or Memcached backend.

### Переход на новые настройки кэша

До обновления проверьте настройки Django из примера выше. Теперь
`get_default_cache()` и `QuerySetCache()` применяют их при создании общего
кэша. После изменения настроек перезапустите всех читателей и писателей.
Значения из примера сохраняют прежнее поведение QuerySet. Явные настройки
имеют приоритет над `NOVA["CACHE_BACKEND"]` и `NOVA["CACHE_TTL"]`.
Лимит ограничивает число записей в памяти или размер локального индекса
остальных бэкендов. Срок задаётся в секундах. `QuerySetCache(ttl=30)`
переопределяет срок новых записей. При попадании срок остаётся прежним.
С явно переданным бэкендом используется отдельное состояние и срок 300 секунд,
если не указан другой.

Поддерживаются `memory`, `null`, `redis`, `memcached` и `django`.
Бэкенд null хранит данные локально. Все экземпляры QuerySetCache с одним
бэкендом null используют срок, заданный при записи результата.
Redis использует `NOVA_REDIS_URL`. Memcached подключается к стандартному
локальному серверу. Адаптер Django делегирует сериализацию и очистку
стандартному кэшу Django. Для него используйте изолированное доверенное
хранилище. Для других адресов или пространств ключей задайте бэкенд явно.

При `NOVA_CACHE_BACKEND = "django"` инвалидация QuerySet действует в рамках
одного процесса. При каждом создании кэша по умолчанию Nova выбирает новое
пространство ключей. Сброс кэша по умолчанию сохраняет посторонние записи.
Старые результаты остаются до истечения TTL. Для инвалидации между процессами
используйте встроенный бэкенд Redis или Memcached.

For a custom backend, create a cache at application startup and connect
invalidation to that same cache in every reader and writer process:

```python
from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache

# Article is an installed NovaModel with cache_enabled=True.
# backend is a configured synchronous cache backend.
cache = QuerySetCache(backend=backend, ttl=60)
connect_invalidation(Article, cache=cache)

rows = cache.get_or_set(Article.objects.order_by("pk"))
```

The returned object is a list. Use a fresh queryset for a new read. Ordinary
Django queryset evaluation without the cache API keeps Django's behavior.

Cache tracing records hits, misses, row counts and invalidation counts.
If the tracing provider raises an ordinary exception while recording a span
attribute, the cache operation continues. Database errors and cancellation
still propagate to the caller.

Трассировка кэша фиксирует попадания, промахи, число строк и количество
удалённых записей. Если при записи атрибута трассировки возникает обычное
исключение, операция с кэшем продолжается. Ошибки БД и отмена операции
по-прежнему передаются вызывающему коду.

## Invalidation and concurrent writes

Signal-driven invalidation runs after a successful commit on the signal's
database alias. Rollback discards it. In autocommit mode it runs immediately.
In multi-table inheritance, saving a child also invalidates the cache for its
concrete parent tables, even for a partial update.
Cache reads inside `atomic()` or with autocommit disabled use the database.

**EN**  Prefer `transaction.atomic(using=alias)` with Django autocommit enabled. For manual commits, Django rejects `on_commit()` outside an atomic block. Nova now logs the affected model and database instead of raising after SQL. After each successful `transaction.commit(using=alias)`, call `cache.invalidate_model(Model._meta.label_lower, db=alias)` for every affected table, including through tables, on each cache in use. Do this before allowing cached reads. Skip invalidation after rollback. Omitting this step can serve stale data until expiry.

**RU**  Предпочтительнее `transaction.atomic(using=alias)` при включённом автоматическом подтверждении транзакций Django. В ручном режиме Django запрещает `on_commit()` вне атомарного блока. Теперь Nova записывает в журнал имя модели и алиас БД без исключения после выполнения SQL. После каждого успешного `transaction.commit(using=alias)` вызовите `cache.invalidate_model(Model._meta.label_lower, db=alias)` для всех затронутых таблиц, включая промежуточные, в каждом используемом кэше. Сделайте это до чтения из кэша. При откате инвалидация не нужна. Без явного сброса устаревшие данные могут оставаться в кэше до истечения TTL.

Backends implementing the shared generation contract store a token for each
model/database scope. Result keys include the generations captured before SQL.
A late fill remains under its original generations even if a commit occurs while
the query is running. Writers must subscribe even if they have never read the
cached query. Process-local backends only coordinate their shared local state.

Ordinary joins and supported string prefetch paths track related models and M2M
through tables. Save/delete signals and supported M2M manager changes invalidate
those scopes. Query plans whose dependencies cannot be determined use uncached
execution; custom `Prefetch`, raw SQL, subqueries, and routing can cross that
boundary. Review `nova.cache.dependencies` when introducing a new query shape.

A proxy and its concrete model have separate result keys so each query returns
instances of the requested class. They share the concrete model's invalidation
scope. A save or delete through either class invalidates direct reads, joins and
prefetches that depend on that table after commit. Load proxy classes before
connecting invalidation in each writer process.

У прокси-модели и её конкретной модели разные ключи результатов, поэтому
запрос возвращает экземпляры запрошенного класса. Обе модели используют общую
область инвалидации конкретной модели. После фиксации записи или удаления
через любой из этих классов кэш сбрасывает зависимые результаты прямых
запросов, соединений и `prefetch_related()`. В каждом пишущем процессе
загрузите прокси-классы до подключения обработчиков инвалидации.

For multi-table inheritance, each model loaded along a supported prefetch path
also depends on its concrete ancestors. If `Edition` inherits `title` from
`Publication`, saving a `Publication` invalidates cached
`Shelf.objects.prefetch_related("edition")` results after commit. A rollback
preserves the cached results.

При многотабличном наследовании для каждой модели в поддерживаемом пути
`prefetch_related()` кэш учитывает и таблицы её предков. Если `Edition`
наследует поле `title` от `Publication`, то после фиксации изменений
`Publication` кэш сбрасывает результаты `Shelf.objects.prefetch_related("edition")`.
При откате транзакции результаты остаются в кэше.

Selected annotations bypass the cache because identical SQL can produce different
Python values through Django's output field converters. The only exception is a
plain `Value` with an uncustomized `JSONField`. Result keys use namespace
`nova:qs:v6` and include the ordered projection. A rolling upgrade starts
with cold result keys. Let old keys expire normally.

Ключи результатов `nova:qs:v6` учитывают порядок полей. При обновлении кэш
заполнится заново. Старые ключи можно оставить до истечения TTL.

Bulk writes and raw SQL may bypass the relevant signals. Arrange explicit
invalidation after commit for every affected model/database scope, including a
through table when changing its rows directly. Cache TTL is not a replacement
for that notification.

### Parent deletion and cached child rows

Deleting a parent can change a child's foreign key without a child
`post_save` signal. When invalidation is connected, Nova invalidates
the affected model on commit, including for `SET_NULL`, `SET_DEFAULT`
and `SET(value)`. The invalidation applies to the whole model on that
database, even if no matching child row exists. A rollback preserves
the cached results.

Redis and Memcached skip ORM snapshots for models with custom
`__setattr__` or unsupported write descriptors, including models in
loaded relations. This avoids transforming the same value twice.
Expect a database read on subsequent calls for these rows.

При удалении родителя Django может изменить внешний ключ дочерней строки
без сигнала `post_save`. Если подключена инвалидация, Nova после фиксации
транзакции сбрасывает кэш затронутой модели, в том числе для `SET_NULL`,
`SET_DEFAULT` и `SET(value)`. Сброс действует на всю модель в этой базе,
даже если подходящих дочерних строк нет. При откате кэш сохраняется.

Для моделей с собственным `__setattr__` или неподдерживаемым дескриптором
записи Nova обходит кэш объектов ORM в Redis и Memcached. Это относится
и к загруженным связям. При повторном чтении Nova обращается к базе,
чтобы избежать двойного преобразования значений.

## Remote cache migration

Redis, async Redis and Memcached now use `SafeSerializer` by default. It writes
versioned JSON (`nova:safe:v1:`) with explicit tags for tuples, bytes, finite
decimals, UUIDs, dates, times, datetimes and time intervals. It also accepts
finite JSON numbers, strings, booleans, nulls, lists and string-keyed dictionaries.
Times retain the UTC offset and fold. A named time zone does not round-trip.
Unsupported Python objects raise `TypeError` on direct writes. Old or malformed
bytes are cache misses. The decoder never falls back to pickle.

1. Give the new deployment a fresh Redis `key_prefix` or Memcached `namespace`.
   Move all readers and writers together, including workers that only invalidate
   entries. Mixed versions with different generation keys can serve stale data.
2. Rebuild cached results from the database. Expect extra reads during warm-up.
   Let old keys expire or delete only the old application's keys. Do not decode
   old values to populate the new store.
3. Use the same data format in each process. Keep `JSONSerializer()` if you
   deliberately use the earlier strict JSON format. Use `PickleSerializer()`
   only as an explicit, temporary opt-in for an isolated legacy deployment
   where every writer is trusted to execute Python code.

Install the clients before running the example. The `cache` extra supplies
the Redis client. For Memcached install `pymemcache` separately.

Перед запуском примера установите клиенты. В набор `cache` входит клиент
Redis. Для Memcached отдельно установите `pymemcache`.

```bash
uv add 'django-nova[cache]' pymemcache
```

```python
from nova.cache.backends.memcached import MemcachedCacheBackend
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.queryset_cache import QuerySetCache

redis_cache = QuerySetCache(backend=RedisCacheBackend(key_prefix="shop:prod:cache:v2"))
memcached_cache = QuerySetCache(
    backend=MemcachedCacheBackend(namespace="shop:prod:v2")
)
```

The default remote QuerySet cache uses separate result keys and stores only
field values and the loaded relations described by the query. The reader uses
its own model, projection, database and relation metadata. Access the results
through `QuerySetCache`. A raw backend read returns data without hydrated models.
Wrappers should forward the backend's `requires_data_rows` property. Queries with
`FilteredRelation`, managers bound to a parent instance, and prefetches combined
with `only()` or `defer()` use the database to preserve Django's relation state.
Unsupported field values also bypass caching.

The default remote cache bypasses the entire query if any loaded model has a
custom `from_db()` or `__init__()`, including inherited overrides. It also
bypasses queries when a model-specific or global receiver handles `pre_init`
or `post_init` for any loaded model.
This includes nested `select_related()` and `prefetch_related()` paths.
Rebuilding an instance from its cached fields could apply the same conversion
twice. Local memory snapshots and projections that return only values remain
eligible for caching.

Remote ORM snapshots now use `nova:rows:v2` and separate result keys. Expect
a cold cache for models and named rows. If Django shares an instance across
rows on a prefetch path, a cache hit preserves that shared reference within
the result. Equal primary keys alone do not merge objects. Each read builds
a fresh graph, so edits remain local to the caller.

Restrict cache access. A writer can still forge data, alter metadata or exhaust
resources. Never use cached data as proof of identity or authorization.

## Переход на новый формат удалённого кэша

Redis, асинхронный Redis и Memcached по умолчанию используют `SafeSerializer`.
Формат `nova:safe:v1:` хранит JSON с метками для кортежей, байтов, конечных
`Decimal`, UUID, дат, времени и интервалов. Поддерживаются также обычные
значения JSON с конечными числами и строковыми ключами словарей. Для времени
сохраняются смещение UTC и `fold`. Имя часового пояса не сохраняется.
При прямой записи неподдерживаемого объекта возникает `TypeError`. Устаревшие
и некорректные записи считаются промахом. Чтение через pickle автоматически
не включается.

1. Выделите новый `key_prefix` для Redis или `namespace` для Memcached, как
   в примере выше. Обновите одновременно читателей, писателей и процессы
   инвалидации. Разные поколения ключей могут привести к устаревшим ответам.
2. Заполните кэш заново из БД. При прогреве нагрузка на БД возрастёт. Дождитесь
   истечения TTL старых записей или удалите только ключи прежнего приложения.
   Не загружайте для переноса старые объекты pickle.
3. Используйте один формат во всех процессах. Для прежнего строгого JSON
   оставьте явный `serializer=JSONSerializer()`. Временно вернуть
   `serializer=PickleSerializer()` допустимо только в изолированном хранилище,
   где каждому писателю можно доверить выполнение кода Python.

ORM-кэш использует отдельные ключи. Он сохраняет значения полей и загруженные
связи из запроса. Модель, проекция, БД и схема связей определяются локально.
Читайте объекты через `QuerySetCache`. При прямом обращении к бэкенду вы получите
данные без восстановления моделей. В обёртках передавайте свойство бэкенда
`requires_data_rows`. Для запросов с `FilteredRelation`, менеджеров
с привязанным родительским объектом и сочетания `prefetch_related()` с `only()`
или `defer()` Nova обращается к БД, чтобы сохранить состояние связей Django.
Неподдерживаемые значения полей также не кэшируются.

Nova обходит стандартный удалённый кэш для всего запроса, если хотя бы одна
загружаемая модель переопределяет `from_db()` или `__init__()` либо наследует
такую реализацию. То же правило действует, если для модели или глобально
зарегистрирован обработчик `pre_init` или `post_init`. Проверка охватывает
и вложенные связи в `select_related()` и `prefetch_related()`.
Восстановление модели из кэшированных полей могло бы повторить преобразование.
Локальные копии в памяти и запросы, возвращающие только значения полей,
по-прежнему можно кэшировать.

Удалённые снимки ORM теперь используют формат `nova:rows:v2` и отдельные ключи.
При первом чтении моделей и именованных кортежей кэш заполнится заново.
Если при предварительной загрузке Django использует один экземпляр для
нескольких строк одной связи, чтение из кэша сохраняет общую ссылку внутри
результата. Само по себе совпадение ключей не объединяет объекты.
Каждое чтение создаёт независимый набор объектов.

Ограничьте права доступа. Писатель может подменить значения, изменить метаданные
или исчерпать ресурсы. Не используйте кэш для подтверждения личности или прав.

### Choosing a Redis database

Check calls to `RedisCacheBackend(url=...)` and `AsyncRedisCacheBackend(url=...)`
before upgrading. Older versions ignored the deprecated argument. It now
selects an independent pool for that URL. If both are supplied, `client`
takes precedence. With neither, the backend uses Nova's shared client.
For a custom address, create the client explicitly and keep it for the
application lifetime. Set `url` from trusted configuration.

The shared pool reads `NOVA_REDIS_URL` when it is created. Restart workers
after changing that setting. Check the port and database before deployment.
A zero port or a nonnumeric database path in a Redis URL now raises
`NovaCacheError`. The error omits the URL to protect credentials.

```python
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend

sync_cache = RedisCacheBackend(client=Redis.from_url(url))
async_cache = AsyncRedisCacheBackend(client=AsyncRedis.from_url(url))
```

### Выбор базы Redis

Перед обновлением проверьте вызовы `RedisCacheBackend(url=...)` и
`AsyncRedisCacheBackend(url=...)`. Раньше устаревший аргумент игнорировался.
Теперь он задаёт адрес и базу для отдельного пула. Если указаны оба
аргумента, приоритет имеет `client`. Без аргументов используется общий клиент
Nova. Для своего адреса явно создайте клиент на время работы приложения,
как в примере выше. Получайте `url` из доверенной конфигурации.

Общий пул читает `NOVA_REDIS_URL` при создании. После изменения настройки
перезапустите воркеры. До развёртывания проверьте порт и номер базы.
Нулевой порт или нечисловой номер базы в пути Redis URL теперь вызывают
`NovaCacheError`. Сообщение об ошибке не содержит адреса с учётными данными.

## Clearing a shared cache

Redis and async Redis now use the default prefix `nova:cache` for cache data and
generation keys. Upgrade readers and writers together. Existing entries under
the old prefix will miss. Choose an exclusive prefix if you override it. The
old prefix `nova` also matches locks, rate limits and replica metrics.

### Memcached migration

Memcached now uses `namespace="default"` unless configured otherwise. Give
each application and environment its own nonempty name, such as
`namespace="my-app:production"`. Configure every reader and writer in the
same group identically. `clear()` rotates a shared token for entries and
generation metadata. Old keys become unreachable and stay on the server
until expiry or eviction. Set finite result TTLs. Allow room for 41 extra
key bytes and one metadata read per operation. Custom clients require a
single-attempt, acknowledged generation writer.

Upgrade readers and writers together. Expect cold caches because the new
default never falls back to legacy unprefixed keys. If a dedicated instance
must keep raw keys temporarily, pass `namespace=None`. In this mode `clear()`
raises `NovaCacheError`. Only an explicit
`backend.clear(allow_global_clear=True)` in this mode can run server-wide
`flush_all()`. Never enable it on a shared server.

### Переход на новый режим очистки Memcached

По умолчанию Memcached использует `namespace="default"`. Выберите отдельное
имя для каждого приложения и окружения, например `namespace="my-app:production"`.
Укажите его во всех процессах одной группы. Метод `clear()` меняет общий токен
для данных и поколений. Старые записи остаются на сервере до истечения TTL
или вытеснения. Задавайте конечный TTL для результатов. Учитывайте ещё 41 байт
в ключе и дополнительное чтение метаданных на операцию. Для нестандартного
клиента нужен `generation_writer` с подтверждением записи без повторной отправки.

Обновляйте все процессы одновременно. Новый режим не читает старые ключи
без префикса, и после обновления кэш заполнится заново. Для временного доступа
к старым ключам на выделенном сервере задайте `namespace=None`. В этом режиме
`clear()` выдаст `NovaCacheError`. Только явный вызов
`backend.clear(allow_global_clear=True)` в этом режиме выполнит `flush_all()`
для всего сервера. На общем сервере такой вызов недопустим.

## Failures and object ownership

The built-in memory backend removes reverse-index entries when cache values
expire or are evicted. Expiry is lazy. Failed deletes stay indexed for retry.
For other backends, the local dependency index retains at most 1,000 result
keys by default. A miss drops the matching entry. Observing a changed shared
generation drops all entries for the old token. At capacity, the oldest entry
leaves the index. For backends without shared generations, Nova first deletes
the cached value and skips new entries if deletion fails. A nonpositive
`QuerySetCache` TTL prevents new fills, including on the null backend.

Для бэкендов, кроме встроенного кэша в памяти, локальный индекс зависимостей
по умолчанию хранит до 1 000 ключей. Промах удаляет запись из индекса.
При обнаружении смены поколения Nova удаляет записи с прежним токеном.
При достижении лимита из индекса выбывает старейшая запись. Если бэкенд
не поддерживает общие поколения, Nova сначала удаляет само значение.
При ошибке удаления новые записи не добавляются. При неположительном TTL
`QuerySetCache` не записывает новые результаты даже для бэкенда null.

Generation metadata must be available before shared results can be trusted.
Metadata loss and failed operations are handled conservatively, but cache
invalidation cannot guarantee immediate notification to remote processes during
a network partition. The implementation logs failures and retries locally;
choose an operational policy appropriate for the data's consistency needs.

Mutable lists, models, JSON, and loaded relations returned to one caller must not
change stored values or another caller's results. Two independent capabilities
control whether a defensive copy can be omitted:

| Capability | Guarantee |
|---|---|
| `returns_detached_values` | Every successful read returns an independent mutable graph. |
| `stores_detached_values` | A write captures an independent value synchronously before returning and does not mutate its input. |

A read guarantee does not grant a write guarantee. Implementations and custom
serializers must explicitly preserve each contract. Backends without the relevant
guarantee retain defensive copying. Failed copying, serialization, or publication
on the fill path returns the ORM result according to the cache's failure contract.

## Measure the workload

Measure actual hit rate after invalidations, miss cost, write cost, and tail
latency. A cache hit can be faster while the mixed workload is slower. Compare
ordinary timing runs separately from diagnostics with additional instrumentation;
GC overlap is wall-clock overlap, not a measured counterfactual speedup.

See [testing](testing.md) and the [cache API](api/cache.md).
