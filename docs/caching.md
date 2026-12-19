# QuerySet caching

This page describes the development checkout. The distributed generation,
relation-dependency, and ownership guarantees added after v0.6.2 must be present
in the installed source before relying on them. Check the changelog for your
release.

## Enable and connect

Set `cache_enabled=True` in the model's `NovaConfig`. Nova's app configuration
connects invalidation for enabled models at Django startup. The default
`QuerySetCache` and `get_default_cache()` share the default process-local state.

The instance filling a cache miss sets the lifetime of that entry with its
`ttl` argument (default 300 seconds), even when sharing the default backend.
This explicit TTL overrides the memory backend's own default. A hit by another
instance keeps the original deadline. Use separate backends if readers need
different freshness guarantees.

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

## Invalidation and concurrent writes

Signal-driven invalidation runs after a successful commit on the signal's
database alias. Rollback discards it. In autocommit mode it runs immediately.
In multi-table inheritance, saving a child also invalidates the cache for its
concrete parent tables, even for a partial update.
Cache reads inside `atomic()` or with autocommit disabled use the database.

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

Selected annotations bypass the cache because identical SQL can produce different
Python values through Django's output field converters. The only exception is a
plain `Value` with an uncustomized `JSONField`. Result keys use namespace
`nova:qs:v5` so old entries cannot be reused.

Bulk writes and raw SQL may bypass the relevant signals. Arrange explicit
invalidation after commit for every affected model/database scope, including a
through table when changing its rows directly. Cache TTL is not a replacement
for that notification.

## Remote cache trust

Redis, async Redis and Memcached default to Python pickle for compatibility with
ORM results. **All writers must be as trusted as application code.** Unpickling
can execute code before envelope checks or error handling. Isolate environments
and restrict write access at the service or network boundary. A key prefix
alone provides no access control.

For data-only entries, pass `serializer=JSONSerializer()` from
`nova.cache.backends.serializers` to the backend and use a new, isolated
namespace. This format accepts only JSON values with string object keys and
finite numbers. It rejects model instances and tuples and never reads pickle.
For example, cache a list of dictionaries with JSON-compatible values.
Validate the decoded data against your application schema before using it.
JSON prevents Python object reconstruction, but a writer can still alter
results, forge metadata or exhaust resources. Do not treat cache data as
authorization or rely on it for integrity checks.

## Clearing a shared cache

Redis and async Redis now use the default prefix `nova:cache` for cache data and
generation keys. Upgrade readers and writers together. Existing entries under
the old prefix will miss. Choose an exclusive prefix if you override it. The
old prefix `nova` also matches locks, rate limits and replica metrics.

For shared Memcached instances pass a distinct, nonempty
`namespace="my-app:production"` to every `MemcachedCacheBackend` in the group.
A clear rotates a shared token for data and generation keys. Old entries
remain unreachable until expiry or eviction, so set finite TTLs for results.
This mode adds a metadata read and requires an acknowledged generation writer.
**Without a namespace, Memcached clear still calls server-wide `flush_all()`
for compatibility. Use that mode only on a dedicated instance.**

## Failures and object ownership

The built-in memory backend removes reverse-index entries when cache values
expire or are evicted. Expiry is lazy. Failed deletes stay indexed for retry.
Other backends may evict entries independently of the local dependency index.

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
