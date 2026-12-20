# Query API

## Wide relation trees

SQLite allows up to 64 tables in a join. Automatic plans use at most 63
relationship joins, counting shared prefixes once. Both `.auto()` and `.aauto()`
load the remaining branches with `prefetch_related()`. Wide schemas can therefore
require several queries. Allow for any additional joins from your own queryset.

SQLite допускает до 64 таблиц в одном соединении. Автоматический план
использует до 63 соединений по связям, считая общие части путей один раз.
Методы `.auto()` и `.aauto()` загружают остальные ветви через `prefetch_related()`.
Для широких схем может потребоваться несколько запросов. Учитывайте также
дополнительные соединения, заданные в самом QuerySet.

## Projecting related fields

In `only()` and `defer()`, automatic plans recognize both `author__name` and
`author_id__name`. At each level the planner keeps the foreign keys needed
for joins while respecting projections on unrelated fields.

В `only()` и `defer()` автоматический план распознаёт оба варианта пути,
`author__name` и `author_id__name`. На каждом уровне планировщик сохраняет
внешние ключи для соединений и учитывает выбор остальных полей.

## Nested JSON data

When building a query plan, Nova checks Django field metadata at each level.
A `JSONField` described by a nested Pydantic model or a list of models stays
a single column, including when reached through a foreign key.

При построении плана Nova проверяет поля Django на каждом уровне вложенности.
Если модель Pydantic или список моделей описывает содержимое `JSONField`,
Nova читает один столбец, в том числе при доступе через внешний ключ.

## Existing joins

Calling `.auto()` or `.aauto()` after `.select_related()` without arguments
keeps Django's implicit joins, including relations omitted from the schema.
Nova prefetches additional schema paths such as nullable foreign keys.

Если до `.auto()` или `.aauto()` вызвать `.select_related()` без аргументов,
Django загрузит и обязательные связи, отсутствующие в схеме. Nova отдельно
загрузит дополнительные пути схемы, например необязательные внешние ключи.

## Database selection

Choose the database before planning, for example
`Book.objects.using("replica").select_related().auto()`. With a database router,
Nova binds each generated prefetch to that alias, including nested relations.
The same applies to `.aauto()`. An existing Django `Prefetch` keeps its own
queryset and database selection.

Выберите базу данных до построения плана, например
`Book.objects.using("replica").select_related().auto()`. При наличии маршрутизатора
Nova направляет автоматически созданные запросы предзагрузки в указанную базу,
включая запросы для вложенных связей. Это правило действует и для `.aauto()`.
Явно заданный `Prefetch` сохраняет свой QuerySet и выбор базы данных.

## Optional collections

Both `list[Item] | None` and `Optional[list[Item]]` request the same prefetch
as `list[Item]`. Read the loaded collection through its Django related manager.
Prefetching does not add collections to the scalar serializer.

Для `list[Item] | None`, `Optional[list[Item]]` и `list[Item]` планировщик
одинаково загружает коллекцию заранее. Она доступна через менеджер связи
Django. Скалярная сериализация не включает такие коллекции.

::: nova.query.planner
::: nova.query.relations
