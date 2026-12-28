# Installation and configuration

## Requirements

| Dependency | Declared range |
|---|---|
| Python | `>=3.12` |
| Django | `>=5.0,<6.0` |
| Pydantic | `>=2.8,<3.0` |

These ranges come from the package manifest and do not mean that every version
combination has been tested. SQLite supports a local demo and many tests;
PostgreSQL, Redis, and Memcached are used by their respective integration suites.

For deployments, use the latest security patch of Django 5.2 LTS. Django
5.0 and 5.1 remain in the installation range for compatibility only. See the
[security policy](https://github.com/Artem7898/django-nova/blob/main/SECURITY.md)
for supported versions and vulnerability reporting.

## Install in an application

```bash
uv add django-nova
```

Or, in an activated virtual environment:

```bash
python -m pip install django-nova
```

Choose optional dependencies for the integrations you use:

```bash
uv add 'django-nova[redis]'
uv add 'django-nova[drf]'
uv add 'django-nova[fastapi]'
uv add 'django-nova[graphql]'
uv add 'django-nova[observability]'
```

For [experimental FastAPI MCP](fastapi-mcp.md), use `uv sync --locked --extra mcp`
in this checkout. The `fastapi` extra alone does not install MCP.

Для [экспериментальной интеграции FastAPI MCP](fastapi-mcp.md) выполните
`uv sync --locked --extra mcp` в этой ветке. Набор `fastapi` не устанавливает MCP.

For the [combined Redis and Memcached example](caching.md#remote-cache-migration),
install both clients with `uv add 'django-nova[cache]' pymemcache`. The `cache`
extra supplies the Redis client. Memcached alone only needs `pymemcache` alongside Nova.

Для [примера с Redis и Memcached](caching.md#remote-cache-migration) установите
оба клиента командой `uv add 'django-nova[cache]' pymemcache`. Набор `cache`
устанавливает клиент Redis. Если нужен только Memcached, к Nova достаточно
добавить `pymemcache`.

Installing an extra supplies dependencies; it does not configure a service,
start a worker, or confirm an adapter's runtime stability.

Extend the existing Django settings with Nova and your application:

```python
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "nova",
    "articles",
]
```

Retain the other applications your project requires. Keep `contenttypes` enabled;
Nova's Django field helpers use it. Define models in an installed app and import
them after Django has initialized settings and the app registry.

## Work on this repository

```bash
git clone https://github.com/Artem7898/django-nova.git
cd django-nova
uv sync --locked --all-extras --dev
uv run --locked python -m examples.dogfooding
```

For a checkout with local changes, run the commands in that checkout. A fresh
clone contains only changes already pushed to the repository. `--locked` detects
a manifest/lockfile mismatch rather than updating the lockfile implicitly.

See the [demo](quickstart.md) and [testing guide](testing.md) for expected output
and integration setup.

## Environment settings helper

`nova.core.config.NovaSettings` reads environment variables such as
`SECRET_KEY`, `DATABASE_URL`, `NOVA_CACHE_BACKEND`, `NOVA_CACHE_TTL` and
`NOVA_REDIS_URL`. Set real application values before calling
`to_django_settings()` and apply the mapping to your Django settings module
before importing `nova.conf`. Treat the mapping as confidential.

Use a single-host PostgreSQL URL (`postgres://` or `postgresql://`) and
percent-encode special characters in credentials. The helper populates
Django's database keys and forwards connection options such as `sslmode`.
It also exports the flat `NOVA_*` keys used by the runtime configuration.
The nested `NOVA` mapping and the original database `URL` remain available for
compatibility. Per-model validation and task worker startup are separate.

If an older settings module only copies `NOVA`, the runtime reads
`NOVA["CACHE_BACKEND"]` and `NOVA["CACHE_TTL"]` as fallbacks.
Each flat key takes precedence independently, including a TTL of zero.
Check these two nested values before upgrading. To keep the previous
defaults, set `NOVA_CACHE_BACKEND = "memory"` and `NOVA_CACHE_TTL = 60`
explicitly. Other settings still require their flat keys.

Если из результата `to_django_settings()` вы переносите только словарь
`NOVA`, то `NovaSettings` теперь читает из него `CACHE_BACKEND` и
`CACHE_TTL`. Явные настройки `NOVA_CACHE_BACKEND` и `NOVA_CACHE_TTL`
имеют приоритет каждая по отдельности, в том числе при нулевом TTL.
Перед обновлением проверьте оба значения в словаре. Чтобы сохранить
прежние значения по умолчанию, укажите `NOVA_CACHE_BACKEND = "memory"`
и `NOVA_CACHE_TTL = 60`. Остальные параметры задаются отдельными ключами.
