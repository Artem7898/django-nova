# Django Nova

Django Nova connects Django models with Pydantic schemas, typed query helpers,
caching, background tasks, and optional tracing. Django remains responsible for
persistence and database semantics.

These pages describe the development checkout. Check the
[changelog](https://github.com/Artem7898/django-nova/blob/main/CHANGELOG.md) for the
version installed in your application. The package is currently marked Beta;
coverage percentages do not establish API stability.

Nova is already used in the author's
[AI Agents Platform](https://github.com/Artem7898/ai-agents-platform) application.
Read the [adoption record](adoption.md) for source evidence and the pinned Nova
revision, and the [Batch Validation & Approval Contract](batch-validation-approval.md)
for the next planned validation workstream.

[Upgrade from 0.7.5 to 0.7.6 · Переход с 0.7.5 на 0.7.6](orm-integrity.md)

[Upgrade from 0.7.4 to 0.7.5 · Переход с 0.7.4 на 0.7.5](orm-integrity.md)

[Upgrade from 0.7.2 to 0.7.3 · Переход с 0.7.2 на 0.7.3](upgrade-0.7.3.md)

[Upgrade from 0.7.1 to 0.7.2 · Переход с 0.7.1 на 0.7.2](upgrade-0.7.2.md)

[Upgrade from 0.7.0 to 0.7.1 · Переход с 0.7.0 на 0.7.1](upgrade-0.7.1.md)

[Upgrade from 0.6.6 to 0.7.0 · Переход с 0.6.6 на 0.7.0](upgrade-0.7.md)

## Start here

1. [Install Nova and configure Django](installation.md).
2. [Run the standalone dogfooding demo](quickstart.md).
3. [Understand validation and serialization](validation.md).
4. [Run the relevant verification suite](testing.md).

## Guides

[Experimental FastAPI MCP · Экспериментальная интеграция FastAPI MCP](fastapi-mcp.md)

| Area | Guide |
|---|---|
| Responsibilities and lifecycle | [Architecture](architecture.md) |
| QuerySet caching and invalidation | [Caching](caching.md) |
| Async task submission and lifecycle | [Background tasks](tasks.md) |
| Spans and optional telemetry | [Tracing](tracing.md) |
| Schema changes and PostgreSQL limits | [Migrations](migrations.md) |
| Coverage and remaining work | [Project status](status.md) |
| First-party application use | [AI Agents Platform integration](adoption.md) |
| Import, validation, persistence, and approval | [Batch Validation & Approval Contract](batch-validation-approval.md) |

## API reference

[Core](api/core.md) · [Validation](api/validation.md) · [Cache](api/cache.md) ·
[Query planning](api/query.md) · [Ecosystem adapters](api/ecosystem.md) ·
[Database](api/db.md) · [Redis](api/redis.md)

Validation is shared across explicit boundaries: Pydantic schemas, Django fields,
`Model.clean()`, and database constraints each retain their responsibilities.
Static typing complements runtime checks. Async helpers do not make every ORM
operation non-blocking, and caching should be measured against the actual workload.
