# FastAPI MCP · Experimental / Экспериментальная интеграция

Django Nova can expose selected model projections as **read-only list tools**
over Streamable HTTP. This feature uses the native [FastAPI MCP API](https://github.com/fastapi/fastapi/blob/0.170.1/docs/en/docs/tutorial/mcp.md).
Installing the extra does not mount any routes. Each tool requires a name,
an explicit Pydantic schema on a Nova model and a row access policy.

Django Nova позволяет читать выбранные данные моделей через инструменты MCP
по Streamable HTTP. Интеграция использует встроенный API FastAPI. Установка
зависимостей сама по себе не добавляет маршрутов. Для каждого инструмента
нужны имя, модель Nova с явной схемой Pydantic и правило доступа к строкам.

## Local demo / Локальный пример

Use this branch's checkout. The published 0.7.6 wheel predates the `mcp` extra.
The demo listens only on loopback and uses a disposable SQLite file. It does
not use your application's database. Start it in a terminal and stop it with
Ctrl+C.

Выполните команды из корня этой ветки. В опубликованной 0.7.6 набора `mcp`
ещё нет. Пример создаёт временную БД SQLite и слушает только локальный
интерфейс. Команда остановки — Ctrl+C.

```bash
uv sync --locked --extra mcp --no-dev
export NOVA_MCP_DEMO_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --locked --extra mcp --no-dev python -m examples.mcp_demo
```

Configure your client for `http://127.0.0.1:8765/mcp`, Streamable HTTP, and
an `Authorization: Bearer <token>` header using the generated value. Keep the
token in the client's secret store. Call `list_articles` with `{"limit": 1}`.
The demo inserts two articles. Only one passes its row policy.

Укажите в клиенте адрес `http://127.0.0.1:8765/mcp`, транспорт Streamable HTTP
и заголовок `Authorization: Bearer <token>` со сгенерированным значением.
Храните токен в защищённом хранилище клиента. Вызовите `list_articles` с
`{"limit": 1}`. Из двух статей правило доступа разрешает вернуть только одну.

```json
{"items": [{"title": "Published article"}], "has_more": false}
```

## Application setup / Подключение к приложению

After Django starts, register the server once **before FastAPI startup**.
The following example assumes an application model `Article` with an
`owner_subject` field and a configured FastMCP authentication provider that
verifies the issuer, audience and required scopes. Replace the policy with
your own tenant and user checks. Deny access when an identity is missing.

После инициализации Django зарегистрируйте сервер один раз **до запуска
FastAPI**. В примере у модели приложения `Article` есть поле `owner_subject`,
а провайдер FastMCP проверяет издателя токена, получателя и требуемые права.
Замените фильтр проверками пользователя и организации из вашего приложения.
При отсутствии идентификатора возвращайте пустой набор.

```python
from fastapi import FastAPI
from fastmcp.server.auth import AccessToken, AuthProvider

from articles.models import Article
from nova.ecosystem.mcp import MCPListTool, mount_fastapi_mcp


def visible_articles(token: AccessToken):
    if not token.subject:
        return Article.objects.none()
    return Article.objects.filter(owner_subject=token.subject).order_by("pk")


def configure_mcp(app: FastAPI, provider: AuthProvider):
    return mount_fastapi_mcp(
        app,
        path="/mcp",
        auth=provider,
        tools=[MCPListTool("list_articles", Article, visible_articles)],
    )
```

## Access and data / Доступ и данные

- **Authentication.** FastAPI `Depends()` rules, including global dependencies,
  do not protect MCP tools. Pass `auth` at registration. The demo uses
  `StaticTokenVerifier` for local tests only. Do not reuse it in production.
- **Authorization.** A synchronous policy receives the authenticated
  `AccessToken` on every call. Return a fresh, unsliced QuerySet of the declared
  model. Scope rows in SQL. Do not log tokens. Use read-only database
  credentials where available. Your policy and custom serializers are trusted
  application code.
- **Projection.** Review all fields and nested objects in the explicit
  Pydantic schema, including computed fields and aliases. The adapter calls
  `to_pydantic()` and serializes the page in JSON mode. A field hidden only
  by a DRF serializer is not necessarily hidden by your Pydantic schema.
- **HTTP.** The default path is `/mcp`. Reserve a fixed path distinct from
  existing routes. FastAPI manages the MCP lifespan and host/origin checks.
  Keep lifespan enabled and follow the upstream deployment guide for public
  hosts. Tools do not appear in OpenAPI. No REST operations are automatically
  exposed, including POST.

- **Аутентификация.** Зависимости FastAPI `Depends()`, включая глобальные,
  не защищают MCP. Передайте `auth` при регистрации. `StaticTokenVerifier`
  предназначен для локального примера и тестов.
- **Права.** При каждом вызове синхронная функция получает проверенный
  `AccessToken`. Верните новый QuerySet указанной модели без среза.
  Ограничивайте строки в SQL. Не записывайте токены в журналы. По возможности
  используйте учётную запись БД только для чтения. Код фильтра и пользовательских
  сериализаторов выполняется с правами приложения.
- **Поля.** Проверьте явную схему Pydantic, в том числе вложенные и вычисляемые
  поля и псевдонимы. Сериализация использует `to_pydantic()` и режим JSON.
  Скрытие поля в сериализаторе DRF само по себе не скрывает его в Pydantic.
- **HTTP.** По умолчанию используется `/mcp`. Выберите отдельный статический
  путь. FastAPI управляет жизненным циклом MCP и проверкой Host и Origin.
  Не отключайте lifespan. Настройку публичного адреса см. в руководстве
  FastAPI. Инструменты не появляются в OpenAPI, а REST-операции, включая
  POST, не становятся инструментами автоматически.

## Pagination / Постраничное чтение

| Argument / Аргумент | Type / Тип | Default / По умолчанию | Range / Диапазон |
|---|---|---:|---:|
| `limit` | integer / целое | 20 | 1–100 |
| `offset` | integer / целое | 0 | 0–10 000 |

Nova keeps an explicit ordering and otherwise orders by primary key. Use a
stable, unique order. The SQL slice fetches at most `limit + 1` parent rows
to determine `has_more`. Nested single-valued relations use the
[FastAPI query plan](api/ecosystem.md). The cap applies to parent rows, not
response bytes. Pages do not share a transaction. If the next offset exceeds
10,000, narrow the policy or use a dedicated export. MCP does not accept
arbitrary filters, field names, model names or write operations.

Nova сохраняет сортировку запроса, а при её отсутствии сортирует по первичному
ключу. Задавайте устойчивый порядок с уникальным ключом. Для расчёта `has_more`
запрос выбирает до `limit + 1` родительских строк. Для одиночных связей
используется [план FastAPI](api/ecosystem.md). Лимит относится к числу строк
и не ограничивает размер ответа в байтах. Страницы не объединены одной
транзакцией. Если следующее смещение превышает 10 000, сузьте выборку или
используйте отдельный экспорт. Клиент не может передать произвольное условие,
название поля, модели или операцию записи.

## Verification / Проверка

```bash
uv run --locked --all-extras pytest -q tests/architecture/test_mcp_optional.py tests/ecosystem/test_fastapi_mcp_http.py tests/query/test_fastapi_router.py
```

The tests exercise the official MCP client over ASGI, independent identities,
HTTP 401, pagination, field projection, nested query counts and the existing
REST contract. The optional module is `nova.ecosystem.mcp`. Existing users of
`to_fastapi_router()` do not need to change their configuration.

Тесты проверяют официальный MCP-клиент через ASGI, изоляцию двух клиентов,
HTTP 401, страницы, поля ответа, число SQL-запросов и существующий REST API.
Модуль `nova.ecosystem.mcp` подключается отдельно. При использовании только
`to_fastapi_router()` менять настройки не требуется.
