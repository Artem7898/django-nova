# Query API

## Wide relation trees

SQLite allows 64 tables per join and normally up to 2,000 result columns.
When a plan could exceed those limits, Nova checks the SQL projection on a
copy of the query. This counts parent tables from multi-table inheritance,
joins required by `order_by()` or `Meta.ordering`, and projections from
`only()` and `defer()`. On PostgreSQL the column budget is 1,664.
Both `.auto()` and `.aauto()` move excess branches to `prefetch_related()`.
Explicit joins remain in place. Keep your own query within the database limits.

SQLite допускает 64 таблицы в одном соединении и обычно до 2 000 столбцов
результата. Если план может превысить эти ограничения, Nova проверяет выборку
на копии запроса. При этом учитываются родительские таблицы при многотабличном
наследовании, соединения для сортировки через `order_by()` или `Meta.ordering`
и выбор полей через `only()` и `defer()`. Для PostgreSQL предел
составляет 1 664 столбца. Методы `.auto()` и `.aauto()` загружают остальные
ветви через `prefetch_related()`. Явно заданные соединения сохраняются.
Убедитесь, что ваш исходный запрос укладывается в ограничения базы данных.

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
Nova adds nullable schema foreign keys to the same query where possible.
Related `only()` and `defer()` projections still apply. A query using only
joins supports `.iterator()` without arguments. If the plan also uses
prefetches (for example, collections), Django requires an explicit batch
size such as `.iterator(chunk_size=100)`.

Если до `.auto()` или `.aauto()` вызвать `.select_related()` без аргументов,
Django загрузит и обязательные связи, отсутствующие в схеме. По возможности
Nova добавит в тот же запрос необязательные внешние ключи из схемы.
Ограничения `only()` и `defer()` для связанных полей сохраняются. Если
используются только соединения, можно вызвать `.iterator()` без аргументов.
При дополнительной предзагрузке, например коллекций, Django требует указать
размер порции данных, например `.iterator(chunk_size=100)`.

## Database selection

Choose the database before planning, for example
`Book.objects.using("replica").select_related().auto()`. With a database router,
Nova binds each generated prefetch to that alias, including nested relations.
The same applies to `.aauto()`. Matching string lookups in `prefetch_related()`
follow this alias. An explicit Django `Prefetch` keeps its own queryset and
database selection, including for automatically loaded descendants.

Выберите базу данных до построения плана, например
`Book.objects.using("replica").select_related().auto()`. При наличии маршрутизатора
Nova направляет автоматически созданные запросы предзагрузки в указанную базу,
включая запросы для вложенных связей. Это правило действует и для `.aauto()`.
Для совпадающих строковых путей в `prefetch_related()` используется та же
база. Явно заданный `Prefetch` сохраняет свой QuerySet и выбор базы данных,
в том числе для автоматически загружаемых вложенных связей.

### Matching related rows across databases

For a reverse relation using `ForeignKey(Group, to_field="slug", …)`,
`Group.objects.using("replica").only("id", "name").auto()` also selects
`slug` when the plan prefetches the collection. This lets Django match
children using the key from the same database. A matching `defer("slug")`
also yields to the required key. With a custom `Prefetch("entries__guest", …)`,
the generated query for `entries` follows the root database unless the
caller selects a different database for that collection.

При обратной связи через `ForeignKey(Group, to_field="slug", …)` запрос
`Group.objects.using("replica").only("id", "name").auto()` также выбирает
`slug`, если план загружает коллекцию. Django сопоставляет строки по ключу
из той же базы. Для обязательного ключа `defer("slug")` тоже не действует.
При пользовательском `Prefetch("entries__guest", …)` автоматически созданный
запрос для `entries` использует базу основного запроса, если для самой
коллекции явно не выбрана другая база.

When a wide query exceeds the join budget, Nova carries the selected and
deferred fields into the generated prefetch. For a reverse one-to-one
relation such as `related_name="bio", related_query_name="profile"`,
use `bio` in the schema. Django uses `profile` to build the join.

Когда широкий запрос превышает лимит соединений, Nova переносит выбор
и отложенную загрузку полей в автоматически созданный запрос предзагрузки.
Для обратной связи один к одному с `related_name="bio"` и
`related_query_name="profile"` укажите в схеме `bio`. Для построения
соединения Django использует `profile`.

### Matching rows on a replica

A reverse one-to-one relation may use a unique column other than the
primary key. For example, if `Bio.team` points to `Team.slug`, Nova
keeps `slug` when the plan loads `bio` in a separate query. This also
applies when a filter consumes the last available join.

With a reverse join, `.auto()` retains both matching columns to validate
the cached owner without an extra query. For a manual `select_related()`
query, include both keys before changing a natural key in memory. If the
child key is deferred, the cached object alone cannot reveal a change to
the owner's key.

On Django 5.0 and 5.1, prefetching a reverse foreign key assigns the
parent to each child. If you put the child queryset on another database,
the router can reject this assignment. Use the same alias for both
levels unless your router explicitly permits this relation. Django 5.2
populates the prefetch cache directly. Direct assignments still follow
the router on all three versions.

For a nested lookup, the intermediate row needs its own connecting key.
The following query also loads `Entry.guest_id` on `replica`, even if the
entry schema only requests `name`.

```python
from django.db.models import Prefetch

teams = (
    Team.objects.using("replica")
    .only("name", "entries__name")
    .prefetch_related(Prefetch("entries__guest", queryset=Guest.objects.using("replica")))
    .auto()
)
```

When checking this behavior, give the same entry different guest IDs in
the two databases. Check the guest's identity and capture SQL on both
connections. Counting queries on the replica alone can miss a deferred
read on the default connection.

### Сопоставление строк на реплике

Обратная связь один к одному может использовать уникальный столбец
вместо первичного ключа. Например, если `Bio.team` ссылается на
`Team.slug`, Nova загружает `slug`, когда план выносит чтение `bio`
в отдельный запрос. Это правило действует и тогда, когда последнее
доступное соединение таблиц потребовалось для фильтра.

Для обратного JOIN метод `.auto()` загружает оба ключа. Это позволяет
проверить владельца в кэше без дополнительного SQL. При ручном
`select_related()` выберите оба ключа до изменения естественного ключа
в памяти. Если ключ дочерней строки отложен, по одному объекту в кэше
нельзя обнаружить смену ключа владельца.

В Django 5.0 и 5.1 при предзагрузке обратного внешнего ключа Django
присваивает каждой дочерней записи родителя. Если для дочернего запроса
выбрана другая база, маршрутизатор может отклонить присваивание.
Выбирайте одну базу для обоих уровней, если маршрутизатор явно не
разрешает такую связь. Django 5.2 заполняет кэш предзагрузки напрямую.
Во всех трёх версиях прямое присваивание проверяет маршрутизатор.

Для вложенной связи промежуточной записи нужен собственный ключ.
В примере выше Nova загружает `Entry.guest_id` на `replica`, даже
если схема записи запрашивает только `name`.

Для проверки задайте разные значения `guest_id` у одной и той же
записи в двух базах. Сверьте полученного гостя и SQL на обоих
подключениях. Если считать запросы только на реплике, можно пропустить
отложенную загрузку поля из основной базы.

## Optional collections

Both `list[Item] | None` and `Optional[list[Item]]` request the same prefetch
as `list[Item]`. Read the loaded collection through its Django related manager.
Prefetching does not add collections to the scalar serializer.

Для `list[Item] | None`, `Optional[list[Item]]` и `list[Item]` планировщик
одинаково загружает коллекцию заранее. Она доступна через менеджер связи
Django. Скалярная сериализация не включает такие коллекции.

## Relations inside collections

When a schema includes `entries: list[EntrySchema]` and each entry has a
nested `guest`, Nova prefetches `entries__guest`. Reading the guest of every
entry through `row.entries.all()` then needs no further queries. The same
rule applies to nested collections. If a reverse collection item references
its parent, Nova keeps the parent's fields available for that second schema.
Recursion stops at a repeated ancestor schema. Nova skips nested properties and
JSON contents and keeps the parent key needed for a foreign key's `to_field`.

Если схема содержит `entries: list[EntrySchema]` и каждый элемент описывает
вложенную связь `guest`, Nova заранее загружает `entries__guest`. При обходе
`row.entries.all()` обращение к гостю каждого элемента не требует дополнительных
запросов. Это правило действует и для вложенных коллекций. Если элемент
обратной связи ссылается на родителя, Nova сохраняет поля родителя для
вложенной схемы. Повтор схемы предка останавливает рекурсию. Nova пропускает
вложенные свойства Python и содержимое JSON, а также сохраняет родительский
ключ для внешней связи с `to_field`.

## Reverse collections

Use the attribute on a Django instance as the DTO field name. For a
`Member.group` foreign key this defaults to `member_set`. With
`related_name="memberships"` and `related_query_name="membership"`, declare
`memberships: list[MemberSchema] | None`. The singular `membership` is for filters.

Имя поля DTO должно совпадать с атрибутом экземпляра Django. Для внешнего
ключа `Member.group` по умолчанию это `member_set`. Если заданы
`related_name="memberships"` и `related_query_name="membership"`, укажите
`memberships: list[MemberSchema] | None`. Имя `membership` используется в фильтрах.

::: nova.query.planner
::: nova.query.relations
