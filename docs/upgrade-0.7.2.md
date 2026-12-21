# Django Nova 0.7.2

## Preparing to upgrade from 0.7.1

These changes require no Django schema migration. Check these behaviors in a
staging environment before changing all readers and writers.

1. **Review write schemas.** A declared scalar field that the caller supplies
   can be written even when an output serializer masks or excludes it.
   Remove read-only fields from input schemas. Check nested primary keys
   against the related row, especially if an alias was used to read another
   attribute. Keep JSON output rules under test. See [validation](validation.md)
   and [DRF](drf.md).
2. **Review partial updates.** If `clean()` changes an array element or a file
   name based on another column, apply the change explicitly and save both
   fields together. Use a full save for custom field values that cannot be
   safely copied. Check foreign keys on the target database, including rows
   that have yet to replicate.
3. **Exercise read paths.** Measure queries for deep collections, nullable
   joins and reverse relations. Keep explicit `Prefetch` querysets on the
   intended database. For iteration with prefetching, supply a chunk size.
   See [automatic loading](api/query.md).
4. **Restart cache readers and writers together.** Load proxy models in
   each writer before connecting invalidation. Retire results produced by
   old writers using your application's namespace or wait for their TTL.
   Plan for extra reads when model initialization hooks bypass remote
   caching. Redis cache connections use binary responses. Use a separate
   client for decoded strings. See [caching](caching.md) and [Redis](api/redis.md).
5. **Check scheduling calls.** If a decorated handler declares `delay`,
   `retry_delay` or `max_retries`, the corresponding keyword now reaches
   the handler. To schedule explicitly, call `engine.submit()` with the
   underlying coroutine function. Pass nonnegative finite delays in seconds
   and a nonnegative integer retry count. See [tasks](tasks.md).
6. **Check telemetry.** Set `NOVA_TRACING_ENABLED` to the intended value
   and verify representative calls with your [tracing provider](tracing.md).

### Additional checks for existing applications

- If you copy a related instance or edit a `to_field` value, reload the
  referring instance or explicitly assign the intended relation before
  validation. For a scalar-or-object schema, check that the scalar branch
  enforces your key restrictions.
- Compare JSON output aliases with your Django column names. Review records
  previously saved with a default in place of an aliased JSON value.
  Upgrading does not restore missing data.
- When readers use `only()` or `defer()`, allow Nova to load keys needed
  to match related rows. Check both the returned rows and the selected
  database with distinct data on each alias.
- Set `max_concurrent` to an integer greater than zero. Monitor failed
  attempts separately from final task results, especially when using retries.

### Checks for existing data

- Test a [nested prefetch on a replica](api/query.md#matching-rows-on-a-replica)
  with different values on the two databases. Retire cached results from the
  previous plans when deploying new readers.
- Check rows written after assigning an unsaved parent or moving a one-to-one
  profile. Reload those rows and validate the nested data. An update that
  previously went through can now fail validation. See [DRF](drf.md#related-objects-that-change-before-a-patch).
- Compare stored JSON with the original input for requests that included
  both the field and its alias. For previously wrapped PostgreSQL arrays,
  check the JSON type of each element before replaying any write. A string
  can be a valid value. Only restore objects when you can verify the intended
  type against the source data. No existing rows are rewritten automatically.
- Check async client shutdown on the event loop that used Redis. On adapters
  without a readable span status, a failed task attempt now retains `ERROR`
  even if a later retry succeeds.

### Many-to-many imports

Check clients sending integer IDs to [generated DRF
serializers](drf.md#integer-many-to-many-keys). Compare previously imported
links with the original files if they contained fractions, blanks or unknown
IDs. The upgrade cannot reconstruct the original selection.

If you already use `django-import-export`, select Nova's internal widget
explicitly on the resource. It was tested with `django-import-export==4.4.8`.
This package is optional. The private module is outside Nova's stable API.
Existing resources continue to use their configured widgets.

```python
from import_export import fields, resources
from nova.ecosystem._import_export import IntegerManyToManyWidget

from .models import Article, Tag


class ArticleResource(resources.ModelResource):
    tags = fields.Field(
        column_name="tags",
        attribute="tags",
        widget=IntegerManyToManyWidget(Tag),
    )

    class Meta:
        model = Article
        fields = ("id", "title", "tags")


def import_articles(dataset):
    return ArticleResource().import_data(
        dataset, use_transactions=True, rollback_on_validation_errors=True
    )
```

Use this widget only with integer primary keys. It accepts `7`, `" 7 "`,
`"1, 7"` and lists of keys. ID `0` is looked up like any other ID. Omit the
column to retain links. Only an explicit empty list clears links in
replacement mode. A blank cell, a fractional number, `"1.0"` or an unknown ID
rejects the selection. An empty CSV cell cannot express a clear operation.
Import resources save scalar fields before M2M fields. The two transaction
options in this example roll back the entire dataset on validation errors.

## Подготовка к переходу с 0.7.1

Изменения не требуют миграции схемы Django. Проверьте эти сценарии на
тестовой среде до обновления всех процессов чтения и записи.

1. **Проверьте схемы записи.** Явно переданное скалярное поле схемы может
   попасть в базу, даже если выходной сериализатор его скрывает или исключает.
   Уберите из входных схем поля только для чтения. Сверьте первичные ключи
   вложенных объектов со связанными строками, особенно если псевдоним
   указывал на другой атрибут. Проверьте правила сериализации JSON.
   См. [валидацию](validation.md) и [DRF](drf.md).
2. **Проверьте частичные записи.** Если `clean()` изменяет элемент массива
   или имя файла в зависимости от другого столбца, внесите изменения явно
   и сохраните оба поля вместе. Если значение пользовательского поля нельзя
   безопасно скопировать, сохраняйте объект целиком. Проверьте внешние ключи
   в базе записи, включая строки, ещё не поступившие на реплику.
3. **Измерьте число запросов** для вложенных коллекций, необязательных
   и обратных связей. Сверьте выбор базы у явных запросов `Prefetch`.
   Для итерации с предзагрузкой задайте размер порции. См.
   [автоматическую загрузку](api/query.md).
4. **Перезапустите процессы чтения и записи кэша вместе.** Загрузите
   прокси-модели в каждом процессе записи до подключения сигналов сброса.
   Очистите устаревшие результаты в пространстве имён приложения или дождитесь
   истечения TTL. При наличии обработчиков инициализации модели возможны
   дополнительные запросы к базе. Для кэша Redis используются бинарные ответы.
   Для декодированных строк создайте отдельный клиент. См. [кэш](caching.md)
   и [Redis](api/redis.md).
5. **Проверьте планирование задач.** Если обработчик с декоратором объявляет
   `delay`, `retry_delay` или `max_retries`, соответствующий именованный
   аргумент передаётся обработчику. Чтобы задать параметры планирования явно,
   передайте исходную асинхронную функцию в `engine.submit()`. Используйте
   конечные неотрицательные задержки в секундах и целое неотрицательное
   число повторов. См. [задачи](tasks.md).
6. **Проверьте телеметрию.** Задайте нужное значение `NOVA_TRACING_ENABLED`
   и проверьте типичные вызовы с вашим [провайдером трассировки](tracing.md).

### Дополнительные проверки для существующих приложений

- После копирования связанного объекта или смены значения `to_field`
  перечитайте ссылающийся экземпляр или явно назначьте нужную связь
  перед проверкой. Если схема принимает и скаляр, и объект, убедитесь,
  что ограничения ключа действуют и для скаляра.
- Сверьте выходные псевдонимы JSON с именами столбцов Django. Проверьте
  записи, в которых раньше могло сохраниться значение по умолчанию.
  Обновление не восстанавливает пропущенные данные.
- При использовании `only()` и `defer()` учитывайте, что Nova дополнительно
  загружает ключи сопоставления. Сверьте полученные строки и выбор базы
  на примере с разными данными в каждой базе.
- Задайте для `max_concurrent` целое число больше нуля. Различайте ошибки
  попыток и итоговый результат задания, особенно при повторах.

### Проверки существующих данных

- Проверьте [вложенную загрузку на реплике](api/query.md) при разных значениях
  в двух базах. При развёртывании сбросьте кэш результатов старых планов.
- Перечитайте строки, сохранённые после назначения ещё не записанного
  родителя или переноса профиля один к одному. Проверьте вложенные данные.
  Обновление, которое раньше проходило, теперь может вернуть ошибку
  валидации. Подробнее в [документации DRF](drf.md).
- Для запросов, содержавших и имя поля, и его псевдоним, сравните JSON
  в базе с исходными данными. Перед повторной записью массива PostgreSQL,
  где применялся `TypedField`, проверьте тип каждого элемента JSON. Строка
  тоже может быть допустимым значением. Восстанавливайте объекты только
  после сверки с источником. Автоматического изменения прежних записей нет.
- Проверьте закрытие асинхронного клиента в том цикле событий, где работал
  Redis. Если адаптер трассировки не даёт прочитать статус интервала, ошибка
  отдельной попытки теперь сохраняет статус `ERROR` и при успешном повторе.

### Импорт связей многие ко многим

Проверьте передачу ключей в [сериализаторы DRF](drf.md#integer-many-to-many-keys).
Если в ранее импортированных файлах встречались дробные значения, пустые
ячейки или неизвестные ключи, сверьте связи с исходными данными. Обновление
не восстанавливает прежний выбор автоматически.

Для импорта подключите `IntegerManyToManyWidget` в ресурсе, как в
[примере выше](#many-to-many-imports). Виджет находится во внутреннем
модуле вне стабильного API Nova. Он проверен с необязательным пакетом
`django-import-export==4.4.8`. Существующие ресурсы продолжают
использовать выбранные в них виджеты.

Виджет предназначен для целочисленных первичных ключей. Допустимы `7`,
`" 7 "`, `"1, 7"` и списки ключей. Ключ `0` проверяется наравне с остальными.
Пропустите колонку для сохранения связей. В режиме замены только явный
пустой список очищает связи. Пустая ячейка CSV, дробное число, `"1.0"`
или неизвестный ключ приводят к отказу. Ресурс сохраняет простые поля
раньше связей M2M. Чтобы при ошибке проверки откатить весь набор данных,
используйте вместе `use_transactions=True` и `rollback_on_validation_errors=True`.
