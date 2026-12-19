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

`QuerySet.update()`,
`bulk_create()`, and `bulk_update()` bypass model `save()` and its validation.
Directly calling `clean()` also omits the preceding field-conversion stage.

## Generated and explicit schemas

The field compiler resolves supported Django types through their class hierarchy.
Unknown fields use `Any`, which preserves values without a specialized Pydantic
type check. Nullable fields, generated timestamps, primary keys, defaults, and
Decimal digit constraints are handled separately. Callable defaults are retained
as factories rather than evaluated while compiling a schema.

A generated `JSONField` schema accepts objects, arrays, strings, numbers and
booleans. Top-level `None` requires `null=True` on a regular JSON field. JSON
values nested in arrays or objects can still contain null. Django's field
validation and configured encoder determine whether a value can be saved.

`auto_now` and `auto_now_add` fields are optional before persistence; Django sets
their values during save. An explicit `pydantic_schema` controls its own required
fields and defaults. Nova does not rewrite that schema from Django metadata.

## Serialization boundary

`to_dict()` selects attributes using the configured schema, or a generated scalar
schema. `to_pydantic()` validates that dictionary against the selected schema.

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

`from_pydantic()` accepts scalar foreign keys under their Django field name,
including nullable references and `to_field` values. Nova assigns the storage
attribute (for example, `owner_id`) without fetching the related row. Nested
writes need an explicit application mapping.

See the [validation API](api/validation.md) for signatures.
