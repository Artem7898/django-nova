# Validation and serialization

`NovaModel.save()` validates the complete model before calling Django's save
implementation. The stages run in this order:

1. Validate the selected Pydantic schema, when `strict_validation=True`.
2. Validate and convert concrete Django fields, assigning cleaned values back to
   the instance.
3. Run `Model.clean()`.
4. Check uniqueness and model constraints.
5. Save through Django.

An earlier failure stops later stages. Nova reports validation failures as
`NovaValidationError`; database errors remain a separate persistence concern.
Database read failures and Django's `SynchronousOnlyOperation` during schema
conversion propagate unchanged. Pre-save checks cannot replace database
constraints under concurrent writes.

## Public validation errors

When Nova wraps a Pydantic conversion failure, use `NovaValidationError.details`
for the top-level schema field and standard error code, for example
`{"amount": "int_parsing"}`. Other locations use `non_field_errors`. Custom
codes become `value_error`. The wrapper no longer chains the original exception,
which could contain rejected values or custom validator text. This change also
applies to reverse conversion in `from_pydantic()`.

For Django validation during save, Nova reports the validation stage and the
first code per concrete field. Common codes include `blank`, `invalid` and
`unique`. Unknown codes become `invalid`. Model errors with undeclared keys
use `non_field_errors`. The standalone `NovaValidationError.from_django()`
factory has no model metadata, so it reports `source="django"` and a code
under `non_field_errors`. Nova omits original validator messages and chains.
Direct Django and Pydantic calls and application errors may include sensitive
text. Handle these exceptions separately.

**Ошибки валидации.** В `NovaValidationError.details` доступны имя поля
и код ошибки. Ошибкам вне поля соответствует ключ `non_field_errors`.
Нестандартные коды Pydantic заменяются на `value_error`, Django — на
`invalid`. При сохранении Nova сообщает этап проверки Django и первый код
ошибки для каждого поля модели. У `NovaValidationError.from_django()` нет
сведений о модели, поэтому код доступен в `non_field_errors`. Nova исключает
сообщения валидаторов и цепочку исходных исключений. Прямые вызовы Django
и Pydantic и ошибки приложения по-прежнему могут раскрыть введённые данные.

When reading a nested property, `to_pydantic()` and strict `save()` wrap
`ValueError` and Django or DRF `ValidationError` in `NovaValidationError`.
They omit the original message and exception chain. Database and permission
errors still propagate.

Если при чтении вложенного свойства возникает `ValueError` или
`ValidationError` из Django либо DRF, `to_pydantic()` и строгий `save()`
вызывают `NovaValidationError` без исходного сообщения и цепочки исключений.
Ошибки базы данных и прав доступа передаются без изменений.

## Strictness and conversion

`NovaConfig(strict_validation=False)` disables only the Pydantic save stage.
Django field validation, conversion, `clean()`, uniqueness, and constraints
still run. It is unrelated to Pydantic's own strict type-coercion configuration.

Calling `to_pydantic()` explicitly still performs schema validation. Successful
Pydantic coercion alone does not rewrite Django fields; the subsequent Django
field stage normalizes values before `clean()`. The [demo](quickstart.md)
exercises a Decimal value supplied as a string.

`save(update_fields=...)` retains full-model validation. For a nonempty
partial update, Nova also reads the stored row inside a transaction on the
write database, using `SELECT FOR UPDATE` where supported. Nova validates the proposed combination of stored and updated values.
A clean hook that changes this projected row requires a full save. Validators
and clean hooks should be free of side effects because they can run twice.
Use database constraints to guard invariants across writers and save hooks.

This includes changes made in place to a nested JSON object or array. If
`clean()` copies a quantity into a JSON snapshot, save both fields together
or use a full save. A rejected partial update leaves the stored row unchanged.

Проверка учитывает изменения внутри вложенных объектов и массивов JSON.
Если `clean()` копирует количество в JSON, сохраняйте оба поля вместе
или выполните полное сохранение. При отказе в частичном обновлении строка
в базе данных останется без изменений.

`QuerySet.update()`,
`bulk_create()`, and `bulk_update()` bypass model `save()` and its validation.
Directly calling `clean()` also omits the preceding field-conversion stage.

## Saving objects loaded with only() or defer()

Nova reads missing columns together from the write database for validation,
including when the row came from a replica. These reads do not add columns to
Django's implicit update. The columns stay deferred even after failed validation.
Assigning or reading a deferred field **before** calling `save()` makes it a
loaded field. Pass `update_fields` to limit the write further.

```python
article = Article.objects.only("title").get(pk=pk)
article.title = "Revised"
article.save()  # A concurrent change to note is preserved.
```

A `clean()` hook may read a deferred field. If it changes an omitted value
during an implicit partial save, Nova raises `NovaValidationError`. Load and
save the dependent fields together. This protection does not resolve conflicting
writes to the same loaded column. For an existing row loaded with
only its primary key, assign a field before saving. Otherwise an implicit
update raises `NovaValidationError`. To copy an object to another database,
load all the fields you intend to copy. See the [migration guide](orm-integrity.md).

### Сохранение после only() и defer()

При обновлении Nova одним запросом читает недостающие для проверки поля
из БД записи, в том числе при загрузке объекта с реплики. Эти чтения не расширяют список полей
для записи. Поля остаются отложенными даже после ошибки валидации.
Если до вызова `save()` прочитать отложенное поле или присвоить ему значение,
Django считает его загруженным. Чтобы ограничить запись, укажите `update_fields`.

В примере выше сохраняется только заголовок. Параллельное изменение `note`
сохранится, даже если `clean()` прочитает это поле. Если при неявном частичном
сохранении `clean()` изменит пропущенное поле, Nova вызовет `NovaValidationError`.
Загрузите и сохраните связанные поля вместе. Это не устраняет конфликты записи
в один и тот же столбец. Если загружен только первичный ключ,
перед сохранением присвойте значение хотя бы одному полю. Иначе неявное
обновление вызовет `NovaValidationError`. Для копирования объекта в другую
БД загрузите все нужные поля. См. [руководство по переходу](orm-integrity.md).

## F() and validated writes

For an existing row, `save()`, `asave()` and the update path of
`update_or_create()` accept `F()` references to compatible local scalar
columns. Numeric fields support addition, subtraction and multiplication
with compatible columns or numeric constants.

```python
from django.db.models import F

article.views = F("views") + 1
article.save(update_fields=["views"])
print(article.views)  # The stored number, including the increment.

article, created = Article.objects.update_or_create(
    pk=article.pk,
    defaults={"views": F("views") + 1},
    create_defaults={"title": "New", "body": "First draft", "views": 1},
)
```

Nova evaluates the expressions on the write database inside a transaction
and requests a row lock on backends that support it. Validation sees the
calculated values. Django applies the expressions in the actual SQL update.
Nova checks the result before commit and replaces each expression with the
stored value. A second save will not repeat the increment. If a hook changes
the result, the transaction rolls back with `expression_changed`. Save signals
can see expressions, so defer external effects until commit.

For `DecimalField`, PostgreSQL rounds the final SQL preview to the destination
scale just as it does on assignment. For two decimal places, `1.005` becomes
`1.01` and `-1.005` becomes `-1.01`. Nova validates that amount before issuing
the original `UPDATE`. Overflow raises `NovaValidationError`. SQLite does not
enforce the declared scale. Nova removes extra trailing zeros from the preview
but rejects excess nonzero digits visible to Django. SQLite may lose
precision beyond 15 significant digits. Use PostgreSQL for exact decimal
arithmetic.

Use concrete `create_defaults` for inserts. A new row cannot reference a prior
value. Unselected expressions on the instance, assignments to keys or
relations, joins and arbitrary functions are unsupported. These raise
`NovaValidationError` with a field code of `unsupported_expression`, including
when `strict_validation=False`. Declared `db_default` values keep their own
validation path. On SQLite, concurrent writers may encounter database lock
errors. Use a short transaction and retry the entire unit of work if needed.

Django's `QuerySet.update()` remains an option for SQL-only updates. It bypasses
model validation and save signals. Use database constraints and
[invalidate affected cached queries](upgrade-0.7.3.md#proxy-invalidation-dn72-06)
after commit when caching is enabled.

### Выражения F() при сохранении

Для существующей строки методы `save()`, `asave()` и ветка обновления
`update_or_create()` принимают ссылки `F()` на совместимые скалярные столбцы
той же таблицы. Числовые поля поддерживают сложение, вычитание и умножение
с совместимыми столбцами или числовыми константами.

В примере выше Nova вычисляет выражение в БД записи внутри транзакции.
Если СУБД поддерживает блокировки строк, Nova блокирует строку. Проверки
получают вычисленное значение, а Django выполняет выражение в SQL-запросе
`UPDATE`. Перед фиксацией Nova сверяет результат с проверенным значением
и записывает в объект итоговое число. Повторный вызов `save()` не повторяет
инкремент. Если обработчик изменил результат, транзакция откатывается с кодом
`expression_changed`. Сигналы сохранения могут увидеть выражение. Отложите
внешние действия до фиксации транзакции.

Для `DecimalField` PostgreSQL округляет итоговое SQL-выражение при проверке
так же, как при записи в целевой столбец. При двух знаках после запятой
`1.005` становится `1.01`, а `-1.005` становится `-1.01`. Nova проверяет эту
сумму до выполнения исходного `UPDATE`. Переполнение вызывает
`NovaValidationError`. SQLite не ограничивает число знаков после запятой.
Nova убирает лишние конечные нули при проверке, но отклоняет лишние ненулевые
цифры, видимые Django. SQLite может потерять точность после 15 значащих
цифр. Для точной десятичной арифметики используйте PostgreSQL.

При вставке у строки нет предыдущего значения. Передайте конкретные значения
через `create_defaults`. Выражения в полях вне списка обновления, присвоение
выражений ключам и связям, переходы по связям и произвольные функции
вызывают `NovaValidationError` с кодом поля `unsupported_expression`, в том
числе при `strict_validation=False`. Для `db_default` сохраняется отдельная
проверка. На SQLite параллельная запись может вызвать ошибку блокировки БД.
Если нужен повтор, повторите всю операцию в короткой транзакции.

Для обновления на уровне SQL доступен `QuerySet.update()`. Этот метод
обходит проверки модели и сигналы сохранения. Используйте ограничения БД
и после фиксации записи [сбросьте кэш затронутых запросов](upgrade-0.7.3.md#proxy-invalidation-dn72-06),
если кэширование включено.

## Writes across databases

For `save()` and `asave()`, Nova runs Django's `unique`, `unique_together`,
`unique_for_date`, `unique_for_month`, `unique_for_year` and model constraint
checks on the write database. An explicit `using=` takes precedence over the
write router. Both checks of a partial save use that database. For example,
`invoice.save(using="billing", update_fields=["number"])` checks uniqueness
in `billing` even when the read router would select a replica.

Check existing data on each database when upgrading. Earlier versions could
miss a duplicate in the destination or reject a value used only elsewhere.
Use a database constraint for guarantees across concurrent writers.
Django's `unique_for_*` checks alone don't create a unique index.

Nova still calls your validation hooks. Call `super()` in overrides to keep
Django's checks. Standalone validation and queries written inside application
hooks keep their own routing rules.

### Запись в несколько баз данных

При вызове `save()` или `asave()` Nova проверяет `unique`, `unique_together`,
`unique_for_date`, `unique_for_month`, `unique_for_year` и ограничения модели
в базе записи. Явный параметр `using=` имеет приоритет перед роутером записи.
Обе проверки при частичном сохранении используют эту же базу. Например,
`invoice.save(using="billing", update_fields=["number"])` проверит уникальность
в `billing`, даже если роутер чтения обычно выбирает реплику.

При обновлении проверьте данные в каждой базе. Раньше проверка могла
пропустить дубликат в целевой базе или отклонить значение, занятое только
в другой базе. Для защиты от одновременных записей нужны ограничения БД.
Проверки `unique_for_*` сами по себе не создают уникального индекса.

Nova по-прежнему вызывает ваши методы валидации. При переопределении
вызывайте `super()`, чтобы сохранить проверки Django. Отдельные вызовы
валидации и запросы в прикладном коде сохраняют собственные правила
маршрутизации.

## Generated and explicit schemas

The field compiler resolves supported Django types through their class hierarchy.
Unknown fields use `Any`, which preserves values without a specialized Pydantic
type check. Nullable fields, generated timestamps, primary keys, defaults, and
Decimal digit constraints are handled separately. Callable defaults are retained
as factories rather than evaluated while compiling a schema.

When a generated schema fills in a Django field default, it validates the
value just as it would an explicit input. For example,
`schema.model_validate({})` converts a duration default of `"PT1M30S"` to
a 90-second `timedelta`. Invalid defaults can now raise Pydantic's
`ValidationError`. Each missing field invokes its factory once. Supplied
fields skip their factories, and defaulted fields stay out of `model_fields_set`.

При подстановке значения Django по умолчанию автосхема проверяет его по тем
же правилам, что и явный ввод. Например, `schema.model_validate({})`
преобразует длительность `"PT1M30S"` в `timedelta` на 90 секунд. Некорректное
значение по умолчанию теперь может вызвать `ValidationError` Pydantic.
Фабрика вызывается один раз для пропущенного поля и не вызывается при явном
вводе. Поля с подставленными значениями не попадают в `model_fields_set`.

A generated `JSONField` schema accepts objects, arrays, strings, numbers and
booleans. Top-level `None` requires `null=True` on a regular JSON field. JSON
values nested in arrays or objects can still contain null. Django's field
validation and configured encoder determine whether a value can be saved.

`auto_now` and `auto_now_add` fields are optional before persistence; Django sets
their values during save. An explicit `pydantic_schema` controls its own required
fields and defaults. Nova does not rewrite that schema from Django metadata.

### Migrating duration and integer fields to 0.7.0

Generated schemas now use `datetime.timedelta` for Django `DurationField`,
including a duration inside `TypedField`. They use `int` for wrapped Django
integer fields, including the small, big and positive variants. Other wrapped
field types keep the `Any` fallback. Explicit schemas are unchanged.

1. Check values supplied to `to_pydantic()` and to saves with strict validation.
   For example, the duration `"PT1M30S"` becomes a 90-second `timedelta` and
   `"0042"` becomes the integer `42`. Duration strings follow Django's format.
   For example, `"-1 day, 23:59:00"` represents minus one minute. Send a
   `timedelta` or a Django-compatible string for a duration. Invalid input
   raises `NovaValidationError`.
2. Prefer native Python values in writes. Calling `to_pydantic()` leaves the
   instance unchanged. Django still validates the field on save, including
   positivity and range checks. No database migration is required.
3. If an integration must keep raw values during the transition, declare
   an explicit schema covering all fields you want to expose. Use `Any` only
   where pass-through is intentional. The example below preserves the two
   original values. Attach it to the model with
   `_nova_config = NovaConfig(pydantic_schema=LegacyInterval)`.

```python
from typing import Any

from pydantic import BaseModel

from nova import NovaConfig


class LegacyInterval(BaseModel):
    elapsed: Any
    count: Any
```

### Переход на 0.7.0 для длительностей и целых чисел

В автоматически созданной схеме `DurationField`, в том числе внутри
`TypedField`, теперь получает тип `datetime.timedelta`. Для целочисленных
полей в `TypedField`, включая варианты small, big и positive, используется
`int`. У остальных обёрнутых полей сохраняется `Any`. Явные схемы не меняются.

1. Проверьте входные данные для `to_pydantic()` и сохранения со строгой
   валидацией. Например, `"PT1M30S"` преобразуется в `timedelta` на 90 секунд,
   а `"0042"` в число `42`. Передавайте длительность как `timedelta` или строку
   в формате Django. Например, `"-1 day, 23:59:00"` означает минус одну минуту.
   Недопустимые значения вызывают `NovaValidationError`.
2. Для записи передавайте значения Python нужного типа. Вызов `to_pydantic()`
   оставляет исходный объект без изменений. При сохранении Django проверяет
   ограничения полей, включая диапазон и знак. Миграция базы данных не требуется.
3. Если на время перехода нужно сохранить исходные значения, перечислите
   все необходимые поля в явной схеме. Укажите `Any` только для тех полей,
   которые нужно передавать без преобразования. Для примера выше добавьте
   в модель `_nova_config = NovaConfig(pydantic_schema=LegacyInterval)`.

### TypedField migration metadata

The first item returned by `TypedField.deconstruct()` is the Django field
name (`str | None`). An unnamed field or its unbound clone returns `None`.
After Django assigns a name, that item is a string.

Первый элемент результата `TypedField.deconstruct()` содержит имя поля
Django (`str | None`). У поля без имени и его непривязанной копии это
`None`. Когда Django назначает имя, поле возвращает строку.

## Serialization boundary

`to_dict()` selects attributes using the configured schema, or a generated scalar
schema. `to_pydantic()` prepares those values for the selected input schema.

- Undeclared fields are not read into the payload. An explicit schema can omit
  the primary key; generated scalar schemas include it.
- `exclude_from_pydantic` applies to automatically generated schemas. For an
  explicit schema, control its declared fields directly.
- File fields become names/paths. Serializing a model does not read file bytes.
- Django `FileField.max_length` describes the stored name. The current compiler
  does not transfer it as a Pydantic value-length limit; Django validation still
  checks the field on save. File size and content validation are separate rules.
- The default scalar representation omits relations, including M2M, so it can be
  used before the model is saved.

Supported explicit nested foreign-key schemas can read a related object.
That may execute SQL if the relation was not loaded. Do not assume that nested
serialization is safe in an async context without preparing its data. Nested
M2M and reverse-relation payloads are not implied by the scalar API.

String validation aliases apply at every level of a supported nested
foreign-key schema. For example, `name: str = Field(validation_alias="by")`
inside the owner schema uses `by` during Pydantic validation. `to_dict()`
keeps `owner.name`. DRF can validate the existing owner during a partial
update or accept a new reference by key.

Nova remaps names inside foreign-key projections only. A `JSONField` passes
its keys unchanged to Pydantic, which applies its own alias and extra-field
rules. The depth limit on model relationships does not apply to JSON objects.

Строковые псевдонимы входных полей действуют на каждом уровне вложенных
схем внешних ключей. Если у поля `name` в схеме владельца задан
`Field(validation_alias="by")`, при проверке Pydantic получит ключ `by`,
а в `to_dict()` сохранится `owner.name`. При частичном обновлении DRF
может проверить прежнего владельца или принять ключ нового.

Nova заменяет имена во вложенных словарях только для внешних ключей.
Ключи `JSONField` передаются в Pydantic без изменений. Псевдонимы и лишние
поля обрабатывает сама схема. Ограничение глубины связей моделей на JSON
не распространяется.

If a nested schema declares `pk`, validation sees the actual primary key of
the related object, even when `pk` is optional or has a string alias.
`to_pydantic()`, strict `save()`, DRF POST and PATCH use the same nested
attributes. PATCH checks the stored relation when omitted and reads only
the replacement when supplied. A declared property may itself run queries.
`to_dict()` continues to return concrete fields under their Django names.

Если вложенная схема объявляет `pk`, при проверке используется первичный
ключ связанного объекта, даже если `pk` необязателен или имеет строковый
псевдоним. `to_pydantic()`, строгий `save()`, POST и PATCH в DRF проверяют
одни и те же атрибуты. При пропуске связи PATCH проверяет сохранённый объект,
при замене читает только новый. Обращение к свойству, указанному в схеме,
может вызвать запросы к БД. В `to_dict()` сохраняются поля модели под
именами Django.

When a required nested reference is missing, `to_pydantic()` and a strict
`save()` report `NovaValidationError` if the schema requires an object.
A database failure while fetching a supplied key or a
`SynchronousOnlyOperation` still propagates to the caller.

Если вложенная схема требует объект, а связь не задана, `to_pydantic()`
и `save()` со строгой проверкой вызывают `NovaValidationError`.
При чтении по заданному ключу ошибки БД и `SynchronousOnlyOperation`
передаются вызывающему коду без изменений.

### Writing a validated input schema

Use an input schema that declares the Django fields callers may write.
A response DTO can omit or mask values. For scalar fields,
`from_pydantic()` now reads the validated attributes explicitly supplied
under the declared names. An omitted field keeps its Django default.
An explicit `None` clears a nullable field. Extra input and computed output
fields cannot supply scalar values.

For example, a supplied `price=42` stays 42 even when `Field(exclude=True)`,
a serialization alias or a serializer hides it in output. If your application
used output rules to prevent a write, remove that field from the input schema.
Move any required transformation to input validation or an explicit mapping.
For `JSONField`, Nova retains Pydantic's `model_dump(exclude_unset=True)`
conversion for the supplied JSON fields, including nested DTO serializers.

Для записи используйте входную схему, в которой перечислены доступные
для записи поля Django. DTO ответа может скрывать или маскировать значения.
Теперь для скалярных полей `from_pydantic()` берёт проверенные значения
явно переданных полей по их объявленным именам. При пропуске поля действует
значение Django по умолчанию. Явный `None` очищает поле, допускающее NULL.
Лишние входные и вычисляемые выходные поля не участвуют в записи скаляров.

Например, переданная цена `price=42` сохранится как 42, даже если на выводе её
скрывает `Field(exclude=True)`, псевдоним или сериализатор. Если приложение
запрещало запись с помощью правил вывода, уберите поле из входной схемы.
Нужные преобразования перенесите в проверку входных данных или задайте явно.
Для переданных полей `JSONField` сохраняется преобразование через
`model_dump(exclude_unset=True)`, включая сериализаторы вложенных DTO.

`from_pydantic()` accepts scalar foreign keys under their Django field name,
including nullable references and `to_field` values. Nova assigns the storage
attribute (for example, `owner_id`) without fetching the related row. Nested
writes need an explicit application mapping.

For foreign keys, `from_pydantic()` reads explicitly supplied, declared
fields by their canonical names. An omitted reference keeps the Django
default. An explicit `None` clears a nullable reference. Output settings such
as `Field(exclude=True)`, serialization aliases and field serializers do not
hide or rewrite a supplied key during this conversion. Control which keys
can be written through the input schema. If a DTO used an output alias
to turn `owner_id` into `owner`, declare the Django name as the schema field
and accept the old input with `owner: int = Field(validation_alias="owner_id")`.

Для внешних ключей `from_pydantic()` берёт явно переданные значения объявленных
полей по их исходным именам. При пропуске связи действует значение Django
по умолчанию. Явный `None` очищает связь, если поле допускает NULL.
`Field(exclude=True)`, псевдонимы и преобразования при выводе не изменяют
переданный ключ. Задавайте доступные для записи связи во входной схеме.
Если DTO переименовывал `owner_id` в `owner` при выводе, используйте имя поля
Django и принимайте старый ключ через `owner: int = Field(validation_alias="owner_id")`.

See the [validation API](api/validation.md) for signatures.

For JSON columns, each supplied field is serialized separately. An outer
`serialization_alias` can rename the output key while the value still goes
to the declared Django column. Aliases and serializers inside the JSON
value remain in effect. If two columns share an output alias, each receives
its own value.

Каждый переданный JSON-столбец сериализуется отдельно. Внешний
`serialization_alias` меняет ключ при выводе, а значение сохраняется
в объявленный столбец Django. Вложенные псевдонимы и сериализаторы
продолжают действовать внутри JSON. При совпадении внешних псевдонимов
каждый столбец получает своё значение.

When a Pydantic schema allows extra keys and a JSON column has an alias,
two inputs can use the alias and the column name at the same time. Nova
writes the validated field. For example, given `left = Field(alias="details")`
and both `details={"count": 4}` and `left={"count": 9}`, Pydantic can
retain the second value in `model_extra`. The JSON column receives
`{"count": 4}`. A field excluded from output stays excluded. Nested
serializers and unrelated extra inputs remain available.

Если схема Pydantic разрешает дополнительные ключи и у столбца JSON
есть псевдоним, во входных данных могут встретиться сразу оба имени.
Nova записывает проверенное поле. Например, для `left = Field(alias="details")`
при одновременной передаче `details={"count": 4}` и `left={"count": 9}`
Pydantic может сохранить второе значение в `model_extra`. В столбец JSON
попадёт `{"count": 4}`. Если поле исключено из вывода, одноимённый
дополнительный ключ его не подставит. Вложенные сериализаторы по-прежнему
могут использовать остальные входные данные.

## Mutable values in partial saves

Nova checks the proposed row using independent copies of mutable fields,
including PostgreSQL arrays. File comparisons use only the names. For a new
upload, both validation passes can check the size before Django writes the
file to storage. If `clean()` updates an array element or a file name from
another field, include both fields in `update_fields` or use a full save.
If a custom value cannot be copied safely, use a full save. A failed partial
save leaves the database unchanged. The initial validation can still change
the instance in memory.

При частичном сохранении Nova проверяет строку на независимых копиях
изменяемых значений, включая массивы PostgreSQL. У файлов Nova сравнивает
только имена. При загрузке нового файла обе проверки могут узнать его размер
до записи в хранилище. Если `clean()` меняет элемент массива или имя
файла на основе другого поля, включите оба поля в `update_fields` или сохраните
объект целиком. Если значение пользовательского поля нельзя безопасно
скопировать, используйте полное сохранение. При отказе в частичной записи
строка в базе не изменится. Первая проверка может изменить объект в памяти.

For `JSONField`, Nova compares the encoded values independently of object key
order, including nested objects. PostgreSQL can return `jsonb` keys in a
different order. Array order and value types still matter. For example,
`[true, 2]` and `[1, 2]` are different.

Для `JSONField` Nova сравнивает значения после кодирования и не учитывает
порядок ключей объектов, в том числе вложенных. PostgreSQL может вернуть
ключи `jsonb` в другом порядке. Порядок элементов массива и типы значений
по-прежнему важны. Например, `[true, 2]` и `[1, 2]` различаются.

The same comparison applies to JSON values inside PostgreSQL
`ArrayField`, including multidimensional arrays. If `clean()` changes
`{"ok": 1}` to `{"ok": true}`, include the array in `update_fields`
or save the whole instance.

Это правило распространяется на JSON в `ArrayField` PostgreSQL, в том
числе в многомерных массивах. Если `clean()` заменяет `{"ok": 1}` на
`{"ok": true}`, включите массив в `update_fields` или сохраните объект целиком.

For JSON numbers, the comparison preserves the digits written by the
field's encoder. A custom codec can distinguish `1.00000000000000001`
from `1.00000000000000002` even though the two values round to the
same Python float. This check also applies to subclasses of PostgreSQL
`ArrayField`. With `TypedField(ArrayField(JSONField()))` and
`ArrayField(TypedField(JSONField()))`, check a write followed by
`refresh_from_db()`. Each JSON object should still be a dictionary.

При сравнении чисел JSON учитываются цифры, которые записывает кодировщик
поля. Пользовательский кодек может различать `1.00000000000000001` и
`1.00000000000000002`, хотя Python округляет оба числа до одного значения
типа float. Проверка распространяется и на наследников `ArrayField`
PostgreSQL. Для `TypedField(ArrayField(JSONField()))` и
`ArrayField(TypedField(JSONField()))` после записи вызовите
`refresh_from_db()`. Каждый JSON-объект должен остаться словарём.

## Foreign keys on the write database

For `save()` and `asave()`, Nova checks standard Django `ForeignKey` and
`OneToOneField` references on the destination database, including `to_field`
and `limit_choices_to`. Both validation passes of a partial save use the same
destination. An explicit `using=` overrides the write router.

Custom field overrides of `clean()` or `validate()` keep their own validation
path. Nova reads persisted nested foreign keys on the write database during
save validation. Queries issued by your own validators follow their normal
routing. Select the database explicitly when they need to follow the write.

При вызове `save()` или `asave()` Nova проверяет стандартные связи Django
`ForeignKey` и `OneToOneField` в базе записи с учётом `to_field` и
`limit_choices_to`. При частичном сохранении обе проверки используют одну
базу. Явный параметр `using=` имеет приоритет перед роутером записи.

Если у поля переопределён метод `clean()` или `validate()`, проверкой
управляет само поле. При проверке перед сохранением Nova читает связанные
объекты для вложенных схем из БД записи. Запросы пользовательских валидаторов
сохраняют обычную маршрутизацию. Для обращения к БД записи укажите её явно.

### Avoiding duplicate foreign key queries / Устранение повторных запросов по внешнему ключу

For a standard foreign key or one-to-one field backed by a database constraint,
a nested schema already reads the related row from the write database. Nova
reuses that lookup for the existence check in the same validation pass. For
example, a simple update with one nested owner now issues one `SELECT` and one
`UPDATE`. A previously loaded `select_related()` object can be stale and is
still checked against the writer. A changed key, custom manager or field,
`limit_choices_to` restrictions or `db_constraint=False` can require a separate
query. Field validators still run.

Для стандартного внешнего ключа или связи один-к-одному с ограничением в БД
Nova использует результат чтения вложенного объекта из БД записи для проверки
его существования в рамках той же валидации. Например, при простом обновлении
с одним вложенным владельцем выполняются один `SELECT` и один `UPDATE`.
Объект из `select_related()` может устареть, поэтому чтение из БД записи
сохраняется. При смене ключа, нестандартном менеджере или поле, ограничениях
`limit_choices_to` или `db_constraint=False` возможен отдельный запрос.
Валидаторы поля продолжают работать.

## Admin page layouts

Pass `FormField` and `DataTable` instances to `AdminPage.layout` to include
their settings in `model_dump()` and `model_dump_json()`. Nested exclusions
still apply. By default, custom subclass fields stay out of the output.
Use `props` or `events` for custom data. Plain input dictionaries still follow
the generic `UIComponent` schema. When reading a saved layout, construct the
typed components explicitly to preserve their settings on the next export.

Передавайте в `AdminPage.layout` экземпляры `FormField` и `DataTable`,
чтобы сохранить их настройки в `model_dump()` и `model_dump_json()`.
Вложенные исключения полей действуют и при экспорте. Дополнительные поля
своих подклассов по умолчанию не выводятся. Используйте `props` или `events`
для своих данных. Обычные словари по-прежнему читаются по общей схеме
`UIComponent`. При чтении сохранённого макета явно создавайте компоненты
нужного типа, чтобы сохранить настройки при повторном экспорте.

## GraphQL schema selection

Call `to_strawberry_type(model_cls=Book)` to use the configured model schema
or `to_strawberry_type(schema=BookSchema)` to supply a schema directly.
Passing both arguments raises `ValueError`, even if they refer to the same
schema. To preserve the previous explicit schema selection, omit `model_cls`.

Вызов `to_strawberry_type(model_cls=Book)` использует схему из настроек
модели, а `to_strawberry_type(schema=BookSchema)` принимает схему напрямую.
Передача обоих аргументов вызывает `ValueError`, даже если схемы совпадают.
Чтобы сохранить прежний выбор явно заданной схемы, уберите `model_cls`.

## JSON expressions / Выражения JSON

When you assign `target = F("source")` between JSON columns, Nova takes
a separate snapshot of the SQL preview before calling `clean()`. It compares
the candidate before writing and the stored value after the update. Object
key order may differ. Array order and JSON types matter, including inside
nested objects. For example, replacing `1` with `true` or `1.0` changes the
result. The comparison uses the destination field's encoder.

If a hook changes the result, Nova raises `NovaValidationError` with
`expression_changed`, rolls back the write and restores the expression on
the instance. To transform the copied data in `clean()`, assign a concrete
value instead of an expression.

При присваивании `target = F("source")` между столбцами JSON Nova сохраняет
отдельный снимок результата SQL до вызова `clean()`. Nova сверяет с ним
значение перед записью и сохранённые данные после обновления. Порядок ключей
объекта может различаться. Порядок элементов массива и типы значений важны
и во вложенных объектах. Например, замена `1` на `true` или `1.0` меняет
результат. При сравнении используется кодировщик целевого поля.

Если обработчик меняет результат, Nova вызывает `NovaValidationError` с
кодом `expression_changed`, откатывает запись и восстанавливает выражение
на экземпляре. Для преобразования скопированных данных в `clean()` присвойте
полю конкретное значение вместо выражения.

## File names changed by clean() / Имена файлов после clean()

**EN** When `Model.clean()` changes `document.name` in place, Nova checks the
new name with the Django field validators before writing to file storage or
the database. This includes pending uploads. A file extension check alone
does not verify the contents.

**RU** Если `Model.clean()` меняет `document.name` на месте, Nova проверяет
новое имя валидаторами поля Django до записи в хранилище файлов или БД.
Проверка распространяется и на новые загрузки. По расширению файла нельзя
подтвердить его содержимое.
