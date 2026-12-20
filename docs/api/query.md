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

::: nova.query.planner
::: nova.query.relations
