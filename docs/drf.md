# Django REST Framework adapter

Install the `drf` extra and initialize Django before importing application
models. `to_drf_serializer()` returns a DRF `ModelSerializer` subclass for a
`NovaModel` with an explicit Pydantic schema in `_nova_config`.

Create the `invoices` app and register it in `INSTALLED_APPS`. Keep the
model and its schema together in `invoices/models.py`.

Сначала создайте приложение `invoices` и добавьте его в `INSTALLED_APPS`.
Поместите модель и схему в файл `invoices/models.py`.

```python
# invoices/models.py
from decimal import Decimal
from typing import Literal

from django.db import models
from pydantic import BaseModel, Field

from nova import NovaConfig, NovaModel


class InvoiceSchema(BaseModel):
    title: str = Field(min_length=3)
    amount: Decimal = Field(gt=0)
    currency: Literal["USD", "EUR"]


class Invoice(NovaModel):
    title = models.CharField(max_length=80)
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=3, default="USD")

    _nova_config = NovaConfig(pydantic_schema=InvoiceSchema)
```

Build the serializer in a separate module after Django loads its models.
Do not import it from `models.py`.

Создавайте сериализатор в отдельном модуле после загрузки моделей Django.
Импорт сериализатора в `models.py` может вызвать `AppRegistryNotReady`.

```python
# invoices/serializers.py
from nova.ecosystem import to_drf_serializer

from .models import Invoice

InvoiceSerializer = to_drf_serializer(Invoice)
```

Apply the migrations and run the example in the Django shell.
Выполните миграции и запустите пример в оболочке Django.

```bash
uv run python manage.py makemigrations invoices
uv run python manage.py migrate
uv run python manage.py shell
```

```python
from invoices.serializers import InvoiceSerializer

serializer = InvoiceSerializer(data={"title": "Invoice", "amount": "12.50"})
serializer.is_valid(raise_exception=True)
invoice = serializer.save()

patch = InvoiceSerializer(invoice, data={"amount": "20.00"}, partial=True)
patch.is_valid(raise_exception=True)
invoice = patch.save()
```

## Validation and persistence

DRF supplies transport fields, conversion, required/read-only behavior, choices,
and its normal model-derived validators. Nova then validates the complete
candidate state through Pydantic. Calling `is_valid()` does not save a row;
validation can read the database for uniqueness checks and relationship lookup.

`save()` still calls the model's authoritative validation lifecycle. Django
`Model.clean()`, uniqueness, and constraints remain active. Overrides supplied
through `serializer.save(**kwargs)` also reach that lifecycle. A rejected save
does not persist the tested invalid row, although DRF's update implementation may
already have assigned values to the in-memory instance.

Pydantic errors are translated into DRF `ValidationError` details. Model-level
errors use `REST_FRAMEWORK["NON_FIELD_ERRORS_KEY"]`, or `non_field_errors` by
default. Nested Pydantic error locations are grouped under their top-level field.
`is_valid(raise_exception=True)` supports normal DRF 400 responses.

For Pydantic rejections the adapter now returns fixed messages such as
`{"amount": ["Invalid value (greater_than)."]}`. Read the standard code from
`serializer.errors["amount"][0].code` in Python. Custom codes become
`value_error`. Undeclared locations use the non-field key. Raw messages, input
and exception chains can expose stored data during PATCH, even for write-only
fields. Remove any dependency on validator text in your API clients.
Django and DRF validation errors raised inside the schema also become
non-field errors with code `value_error`. DRF's own transport checks
still use DRF messages.

При отказе Pydantic адаптер возвращает безопасное сообщение со стандартным
кодом, например `{"amount": ["Invalid value (greater_than)."]}`. В Python
код доступен через `serializer.errors["amount"][0].code`. Нестандартные коды
заменяются на `value_error`, неизвестные поля попадают в общие ошибки.
При PATCH исходный текст валидатора может содержать данные из БД, даже
если поле доступно только для записи. Обновите клиентов, которые разбирали
этот текст. Если валидатор схемы поднимает ошибку валидации Django или DRF,
ответ содержит общую ошибку `value_error`. Для собственных проверок
DRF сохраняет прежние сообщения.

When building the validation payload, Nova also reads properties declared
by nested foreign-key schemas. If a property raises `ValueError` or a Django
or DRF `ValidationError`, POST and PATCH return HTTP 400 with the non-field
code `value_error`. The response omits the property's error text, which can
contain stored data. Database exceptions still propagate.

При подготовке данных для проверки Nova читает свойства, указанные во
вложенных схемах внешних ключей. Если свойство вызывает `ValueError` или
`ValidationError` из Django либо DRF, POST и PATCH возвращают HTTP 400
с общей ошибкой `value_error`. Исходный текст ошибки может содержать
данные из БД, поэтому в ответ он не попадает. Исключения БД передаются
вызывающему коду без изменений.

### Save-time validation / Валидация при сохранении

A generated serializer can pass `is_valid()` and still fail in `Model.clean()`.
During `serializer.save()`, a Nova validation failure now raises a DRF
`ValidationError`. The standard DRF handler returns HTTP 400 with a safe
field error such as `{"title": ["Invalid value (invalid)."]}`. Unprojected
fields and failures without a field use `NON_FIELD_ERRORS_KEY`. Custom error
messages and codes stay out of the response. A rejected write rolls back
on the write database, including any earlier items in a `many=True` create.
Use `transaction.on_commit()` for external effects.

Existing callers can continue catching `NovaValidationError` and reading
`.details`. DRF callers can catch `rest_framework.exceptions.ValidationError`
and inspect `.detail` or `.get_codes()`. The same exception matches both
handlers, so review their order if your application handles them differently.
Read save errors from the exception. `serializer.errors` describes the earlier
`is_valid()` check. Direct ORM saves, database errors and exceptions from
post-commit callbacks retain their own handling.

После успешного `is_valid()` модель всё ещё может отклонить данные в
`Model.clean()`. Если во время `serializer.save()` сгенерированный
сериализатор получает ошибку валидации Nova, стандартный обработчик DRF
возвращает HTTP 400. Например, клиент получит
`{"title": ["Invalid value (invalid)."]}`. Для скрытых полей и ошибок
без привязки к полю используется `NON_FIELD_ERRORS_KEY`. Произвольные
сообщения и коды валидаторов в ответ не попадают. При отказе транзакция
откатывается в БД записи, включая предыдущие элементы пакета `many=True`.
Внешние действия планируйте через `transaction.on_commit()`.

Существующий код может продолжать перехватывать `NovaValidationError`
и читать `.details`. В DRF доступен также перехват
`rest_framework.exceptions.ValidationError` с `.detail` и `.get_codes()`.
Оба обработчика подходят для одного исключения, поэтому проверьте их порядок.
Читайте ошибку сохранения из исключения. В `serializer.errors` остаётся
результат `is_valid()`. Прямой вызов ORM, ошибки БД и исключения из
обработчиков после фиксации транзакции сохраняют прежнее поведение.

The adapter validates Pydantic transformations but does not automatically write
the transformed Pydantic model back to Django. Persisted values follow DRF
conversion and the [Nova/Django validation lifecycle](validation.md). This is
distinct from adapting files and foreign keys for validation.

The 0.6.6 [cross-adapter invoice suite](cross-adapter-validation.md)
demonstrates an application-owned normalization boundary shared with document
import and a domain service. Its view normalizes supplied fields before the
generated serializer, preserves omission/null, and translates save-time errors
for that test application. Its custom response format remains local to the
application. No global exception handler is required.

The [Persistence Safety example](persistence-safety.md) adds a separate
application service with transactions and row locks. Generated serializers
check the target row and request a lock during `save()` on supported databases.
They do not hold a lock across `is_valid()` and `save()`. Use a revision
check to detect changes to the same field or replacement under the same key.

Сгенерированный сериализатор проверяет наличие строки и запрашивает её
блокировку в `save()`, если это поддерживает СУБД. Между `is_valid()` и
`save()` блокировки нет. Для обнаружения правок того же поля или замены
строки с прежним ключом проверяйте ревизию.

### Deletion before validation / Удаление до проверки

A PATCH can need a deferred column after the view has loaded its target.
If that read fails and the row is missing on the write database, generated
serializers report `missing_instance` under the non-field error key during
`is_valid()`. The default DRF handler returns HTTP 400. Refresh the target
before retrying. A successful read adds no extra existence query.

При PATCH для валидации может понадобиться отложенное поле уже после того,
как представление загрузило объект. Если поле не удалось прочитать и строки
уже нет в БД записи, при вызове `is_valid()` сгенерированный сериализатор
возвращает код `missing_instance` среди общих ошибок. Стандартный обработчик
DRF отвечает HTTP 400. Перед повтором заново запросите объект. При успешном
чтении дополнительного запроса на проверку наличия строки нет.

### Update responses / Ответ после обновления

A partial update may race with another writer. For example, if another
connection changes `note` before a PATCH updates `title`, the response
includes the saved `title` and the other writer's `note`. If an update omits
a readable non-key column, Nova uses one extra SELECT on the write database
inside the transaction to capture the parent columns for `serializer.data`.
The snapshot includes changes by save signals. It does not freeze related
tables or include edits committed after the snapshot.

**Migration.** Use `serializer.data` for the response. Both `save()` and
direct `update()` keep returning the input object, which can still hold
unsaved local values in omitted fields. Reload it before a later full save
or pass an explicit `update_fields` to avoid replaying a stale value.

Если перед PATCH поля `title` другое соединение изменило `note`, ответ
содержит новый `title` и сохранённую правку `note`. Когда обновление
пропускает доступный для чтения столбец вне первичного ключа, Nova выполняет
один дополнительный SELECT в транзакции на базе записи. В снимок полей
родительской строки для `serializer.data` входят изменения из обработчиков
сигналов сохранения. Снимок не фиксирует связанные таблицы и не включает
более поздние правки.

**Переход.** Для ответа используйте `serializer.data`. Методы `save()` и
`update()` возвращают исходный объект. В пропущенных полях у него могут
остаться несохранённые локальные значения. Перед полной записью перечитайте
объект или явно укажите `update_fields`, чтобы не записать устаревшее значение.

### Composite keys / Составные ключи

On Django 5.2, an update can repeat one or more components of the row's
composite primary key. Nova checks their values, including foreign keys,
and excludes them from `update_fields`. A changed component still produces
HTTP 400 with code `immutable`. For example, a PATCH on row `(7, 1)` with
`{"tenant": 7, "number": 1, "title": "Draft"}` can update the title.

В Django 5.2 при обновлении можно повторить одно или несколько значений
составного первичного ключа. Nova сверяет их с ключом строки, включая
внешние ключи, и исключает их из `update_fields`. Изменение компонента
по-прежнему возвращает HTTP 400 с кодом `immutable`. Например, запрос
PATCH для строки `(7, 1)` с данными
`{"tenant": 7, "number": 1, "title": "Draft"}` может изменить заголовок.

### Post-save identity / Проверка ключа после сохранения

**EN** Keep the primary key stable in `post_save` receivers. Generated DRF
updates check the target before writing many-to-many links. If the key
changes, DRF reports `immutable` (HTTP 400), restores the original key and
rolls back the scalar update. Reload the object to discard other unsaved
in-memory edits.

**RU** Не меняйте первичный ключ в обработчиках `post_save`. При обновлении
сгенерированный сериализатор DRF проверяет ключ перед записью связей M2M.
Если ключ изменился, DRF возвращает `immutable` (HTTP 400), восстанавливает
ключ и откатывает изменения полей строки. Перечитайте объект, чтобы
отбросить другие несохранённые правки в памяти.

### Full updates from HTML forms / Полное обновление через HTML-форму

On a multipart or URL-encoded PUT, generated serializers preserve omitted
optional Boolean and many-to-many fields. Required checks, explicit field
declarations, creates, JSON and PATCH keep their existing behavior.

**Migration.** Browsers omit unchecked checkboxes and unselected lists.
Send `published=false` to turn a flag off and repeat a key such as
`tags=3&tags=7` to replace the selection. To remove every link, send a JSON
PATCH with `{"tags": []}`. A blank string is not an empty list. If a form
must interpret omission as clearing, declare those fields explicitly in
a serializer subclass to opt into DRF's HTML defaults.

При PUT с `multipart/form-data` или `application/x-www-form-urlencoded`
сгенерированный сериализатор сохраняет значения пропущенных необязательных
логических полей и связей M2M. Проверка обязательных полей, явно объявленные
поля, создание записей, JSON и PATCH работают как прежде.

**Переход.** Браузер обычно пропускает снятый флажок и пустой список выбора.
Для отключения флага передайте `published=false`. Для замены связей повторите
ключ, например `tags=3&tags=7`. Чтобы удалить все связи, отправьте JSON PATCH
с `{"tags": []}`. Пустая строка не равнозначна пустому списку. Если форме
нужно очищать поле при его отсутствии, объявите это поле явно в подклассе
сериализатора, чтобы использовать стандартное поведение HTML-форм DRF.

### Related objects that change before a PATCH

Django can fill in a missing foreign key when saving an object whose
parent received a key after assignment. The adapter checks the key
Django will write, including when a PATCH changes only the title.
Generated updates narrow the write to supplied columns, managed timestamps
and pending parent keys. An explicit ORM call to
`save(update_fields=["title"])` leaves the stored foreign key unchanged.

If a reverse one-to-one profile moved to another owner, reload the
original owner before using its nested data. A cached profile whose
foreign key points to a different owner fails nested validation.

### Изменение связанных объектов перед PATCH

Если при назначении связи у родителя ещё не было ключа, Django может
подставить его при сохранении дочерней записи. Адаптер проверяет ключ,
который попадёт в базу, даже если PATCH меняет только заголовок.
Сгенерированный сериализатор записывает переданные поля, автоматические
отметки времени и ожидающие присвоения ключи родителей.
При явном вызове `save(update_fields=["title"])` внешний ключ в базе
остаётся прежним.

После переноса профиля к другому владельцу перечитайте прежнего
владельца перед использованием вложенных данных. Кэшированный профиль
с ключом другого владельца не проходит вложенную проверку.

## Fields, defaults, and updates

See the [ORM and DRF migration guide](orm-integrity.md) for changes to writes.
Изменения при записи описаны в [руководстве по переходу](orm-integrity.md).

| Case | Behavior |
| --- | --- |
| Field projection | Schema field names that exist on the model, plus the model primary key. Persistence-only fields are not exposed. |
| Read-only fields | Keep DRF's handling of generated IDs, non-editable fields, and generated timestamps; client values are ignored. |
| Required fields | Keep the required transport fields generated by DRF. Pydantic still validates the resulting complete object. |
| Scalar Django defaults on creation | For omitted projected fields with a Django default, evaluate the default during validation and retain that value for save. Callable defaults run once per validated item. |
| Omitted fields on update | Use the current instance for Pydantic cross-field checks. Do not evaluate creation defaults or add omitted fields to the write attributes. |
| `partial=True` | Permit omitted transport fields; supplied invalid values still fail. |
| Nullable/blank fields | Follow DRF/Django field settings and the canonical Pydantic schema. |
| JSON | Keep DRF JSON input and response behavior, with Pydantic validation of the selected schema type. |

Full updates still require DRF-required transport fields. The complete-state
validation payload does not turn an incomplete full update into a PATCH.

Absence and explicit `null` are distinct. For an existing USD invoice with an
EUR creation default, `PATCH {"title": "Updated invoice"}` preserves USD and
does not evaluate that default. A nullable `note` stays unchanged when omitted;
`PATCH {"note": null}` explicitly clears it. `PATCH {"currency": null}` fails
when the currency is non-nullable. Defaults are not a replacement for `null`.
The serializer's write attributes contain only supplied writable fields, while
validation receives the complete merged object. If input comes from a Pydantic
model, preserve its presence information with `model_dump(exclude_unset=True)`
before handing it to a partial serializer; already materialized defaults in a
plain dictionary cannot be distinguished from explicitly supplied values.

A partial update can repair an invalid stored value. Nova overlays incoming
attributes on the current Django values and validates the merged state. Required
inputs remain available even when excluded from Pydantic output with
`Field(exclude=True)`. String validation aliases apply to Pydantic input while
DRF and Django use the field name. Excluding a field from Pydantic output does
not make it private in DRF. Configure transport permissions separately.

A server-generated UUID primary key omitted from the schema stays in
`validated_data` for persistence and is excluded from Pydantic input, including
when the schema sets `extra="forbid"`.

Creation defaults are taken from Django persistence fields. Pydantic-only
defaults are not automatically turned into saved model attributes. Server-side
defaults may appear in `validated_data`, including defaults for projected
read-only fields; client input cannot override those read-only fields.

## Foreign keys and uploaded files

DRF still accepts references to existing related objects. If the schema expects
a scalar foreign-key value, the validation payload uses the referenced Django
field value, including `ForeignKey(to_field=...)`. The original Django instance
remains in `validated_data` for assignment during save.

For a nested or optional nested Pydantic schema, validation uses the resolved
related object. This does not generate a nested DRF serializer: the API input and
output retain DRF's reference representation. Nullable foreign keys can be
cleared with `null` when both model and schema permit it.

An uploaded file is represented by its name only in the Pydantic validation
payload. `validated_data` retains the original uploaded file, including its
contents, for Django storage. Storage can alter the final name; applications
remain responsible for their storage configuration and upload policy.

When a foreign key accepts both a scalar and a nested model, for example
`int | OwnerDetails`, DRF validates the stored key, just as model validation
does. Use a nested model alone (optionally nullable) to require its fields.
If you copy a related instance by changing its key, explicitly reassign the
relation or reload the referencing instance. Nested validation rejects a
cached object whose key disagrees with the stored reference, including
during a partial request that omits the relation.

Если внешний ключ допускает скаляр и вложенную модель, например
`int | OwnerDetails`, DRF проверяет значение ключа так же, как модель.
Чтобы проверять поля связанного объекта, оставьте вложенную модель,
при необходимости разрешив `None`. Если создали копию связанной записи
сменой ключа, назначьте связь заново или перечитайте ссылающийся объект.
При несовпадении ключей вложенная проверка отклонит объект из памяти,
в том числе при частичном запросе без поля связи.

## Boundaries

- Use an application serializer for writable nested objects, custom through
  data, relationship defaults and arbitrary serializer `source` remapping.
- Generated `many=True` creates run in a single transaction on the write
  database, with or without M2M. M2M serializers also validate shared
  overrides before the first insert. Keep each batch on one database.
  Catch exceptions outside the transaction and retry the entire batch.

При создании записей через сгенерированный сериализатор с `many=True` пакет
сохраняется в одной транзакции на одной БД независимо от наличия связей M2M.
Для M2M общие аргументы `save()` проверяются до первой вставки. Обрабатывайте
исключения после выхода из транзакции. Повторяйте пакет целиком.
Для данных промежуточной таблицы и создания вложенных объектов используйте
собственный сериализатор.

- This adapter does not add database locking between `is_valid()` and `save()`.
  Concurrent writes still require appropriate application/DB constraints.

## Batch error format

DRF 3.18 returns errors for invalid items in a dictionary keyed by zero-based
index. For a valid first item and an invalid second item, read
`serializer.errors[1]`. The first item has no entry. JSON object keys are
strings, so an HTTP client reads `"1"`. Earlier versions return a list with
an empty dictionary for each valid item. DRF 3.18 also supports this legacy
format with `REST_FRAMEWORK["LIST_SERIALIZER_ERRORS_AS_DICT"] = False`.
Migrate clients before DRF removes the list option in 3.20.

В DRF 3.18 ошибки пакетной записи возвращаются в словаре с индексами от нуля.
Если ошибка только во втором элементе, в Python она доступна по ключу `1`,
в JSON по ключу `"1"`. Для первого элемента ключа нет. Раньше DRF возвращал
список с пустым словарём для каждого корректного элемента. В DRF 3.18
прежний формат можно временно включить через
`REST_FRAMEWORK["LIST_SERIALIZER_ERRORS_AS_DICT"] = False`.
Обновите клиенты до перехода на DRF 3.20, где планируется удалить эту опцию.

## Verification

```bash
uv sync --locked --all-extras --dev
uv run --locked pytest -q \
  tests/patch_contracts \
  tests/ecosystem/test_drf_runtime.py tests/ecosystem/test_drf_nested_inputs.py \
  tests/ecosystem/test_drf_boundaries.py \
  tests/ecosystem/test_drf_integration.py \
  tests/query/test_drf_compiler.py \
  --cov=nova.ecosystem.drf --cov-branch \
  --cov-report=term-missing --cov-fail-under=85
```

The runtime tests perform real ORM writes and can run with either the default
SQLite settings or `--ds=tests.example_project.settings_postgres`. They also
exercise generated serializers through DRF viewset create and partial-update
actions. Type checking now includes the adapter in both repository Pyright
configurations.

`tests/patch_contracts` uses one invoice fixture at the domain and HTTP levels.
Its canary stores USD while the callable default returns EUR, then patches a
different field. It checks unchanged omitted values, default call counts, and
the candidate passed to real Pydantic validation at both the adapter and ORM
boundaries. Rejected updates compare the entire database row, including fields
that were valid in the same request. A rejected `Model.clean()` now returns HTTP
400 through the built-in DRF exception handler, with the whole row unchanged.

The 0.6.6 extension creates an invoice through POST using a counted USD
default and commits it before installing a separate EUR default. It repeats the
same PATCH twice and checks the whole stored row, complete validation candidates,
and both counters after each request. A subsequent control POST must use EUR
and evaluate the new factory once. The extension also repeats null and rejection
controls and verifies cleanup of Django and compiled Pydantic default bindings.
The 46 focused contract cases passed on SQLite; the author also reported
46 passed on PostgreSQL with no skips. See the
[Regression Contract](batch-validation-approval.md#1-regression-contract)
for verification commands and the scope of those results.

See the [Ecosystem API](api/ecosystem.md), [project status](status.md), and
[verification guide](testing.md). DRF's [serializer guide](https://www.django-rest-framework.org/api-guide/serializers/)
describes the underlying transport and persistence hooks.

## Integer many-to-many keys

For a writable many-to-many field generated by `to_drf_serializer()` with
an integer primary key, pass a list of keys. Nova checks each element before
DRF resolves it. A missing ID rejects the whole selection.

**Since 0.7.3.** The same rules apply to each key in the DRF
input, a single serializer's `save(tags=...)` override and Nova's opt-in
`IntegerManyToManyWidget` for imports.

| Input | Result for an integer primary key |
| --- | --- |
| `7`, `7.0`, `Decimal("7.00")`, `" 7 "` | Look up ID 7 |
| `-0.0` | Look up ID 0 |
| `1.5`, `Decimal("1.00000000000000000001")`, booleans, NaN, infinities | Reject the selection |
| `"1.0"`, `"1e0"`, `""` | Reject the selection, as in 0.7.2 |

Use a finite, whole `float` only when `abs(value) < 2**53`. Beyond this
limit, adjacent keys can become the same number. Integers and exact whole
`Decimal` values can span the signed 64-bit range, subject to the database
field's limits. Nova checks the value it receives. If the JSON parser or
spreadsheet has already rounded a fraction, Nova cannot recover it. Send
integer tokens or preserve the original decimal precision when parsing.

String primary keys keep their original identity. For example, a
`CharField` primary key of `"001"` is distinct from `"1"`.

For PATCH, omit `tags` to keep the current links. Send `{"tags": []}` to
clear a field that allows an empty selection (`blank=True`). An empty string
and an empty object are invalid. Prefer passing keys in `data`. Raw key
lists supplied via `serializer.save(tags=...)` are also checked before
writing the model. Existing model instances and querysets remain supported.

Custom serializer fields retain their own conversion rules. This check
does not change Django's relation manager or third-party widgets. For
imports see the [upgrade guide](upgrade-0.7.2.md#many-to-many-imports).

## Целочисленные ключи связей многие ко многим

Для доступного для записи поля M2M с целочисленным первичным ключом,
которое создаёт `to_drf_serializer()`, передавайте список ключей. Nova
проверяет каждый элемент до поиска объекта в DRF. Если хотя бы одного
ключа нет в базе, весь набор связей остаётся прежним.

**Начиная с 0.7.3.** Правила одинаковы для ключей во входных
данных DRF, аргумента `save(tags=...)` одиночного сериализатора и явно
подключённого виджета импорта Nova `IntegerManyToManyWidget`.

| Ввод | Результат для целочисленного первичного ключа |
| --- | --- |
| `7`, `7.0`, `Decimal("7.00")`, `" 7 "` | Поиск записи с ID 7 |
| `-0.0` | Поиск записи с ID 0 |
| `1.5`, `Decimal("1.00000000000000000001")`, логические значения, NaN, бесконечности | Отказ для всего набора |
| `"1.0"`, `"1e0"`, `""` | Отказ для всего набора, как в 0.7.2 |

Для `float` допустимы только конечные числа без дробной части при
`abs(value) < 2**53`. За этой границей соседние ключи могут округлиться
до одного числа. Целые `int` и точные `Decimal` без дробной части допускаются
в диапазоне знакового 64-битного целого с учётом ограничений поля БД.
Nova проверяет полученное значение. Если при разборе JSON или чтении
таблицы дробная часть уже потеряна, восстановить её нельзя. Передавайте
целые числа или сохраняйте исходную десятичную точность при разборе.

Для строковых первичных ключей всё осталось по-прежнему. Например, при
первичном ключе `CharField` значения `"001"` и `"1"` обозначают разные записи.

В PATCH пропустите `tags`, чтобы сохранить связи. Для очистки поля
с `blank=True` передайте `{"tags": []}`. Пустая строка и пустой объект
недопустимы. Передавайте ключи через `data`. При вызове
`serializer.save(tags=...)` Nova также проверяет списки ключей до записи
модели. Можно по-прежнему передавать объекты моделей и QuerySet.

Пользовательские поля сериализатора сохраняют свои правила преобразования.
Менеджер отношений Django и сторонние виджеты работают как прежде.
Для импорта см. [инструкцию по переходу](upgrade-0.7.2.md#many-to-many-imports).

## Integer foreign keys / Целочисленные внешние ключи

**EN**  For foreign keys targeting integer columns, send an integer, an exact whole number in range, or signed decimal digits with optional outer whitespace. Nova checks the original value before looking up the row. Replace boolean IDs, fractions and decimal strings such as `"1.0"`. A text `to_field` keeps its own rules.

**RU**  Если внешний ключ ссылается на целочисленный столбец, передавайте целое число, точное значение без дробной части в допустимом диапазоне или цифры с необязательным знаком и пробелами по краям. Nova проверяет значение до поиска строки. Замените логические значения, дроби и строки вида `"1.0"`. Для текстового `to_field` действуют прежние правила.
