# Migrating ORM and DRF writes / Переход на новые правила записи ORM и DRF

## Upgrading to 0.7.6 / Переход на 0.7.6

**EN** No database migration is required. Before upgrading, check models with
`db_default` or `GeneratedField` and clients that use partial updates.

- Make `clean()` safe to repeat. Nova checks resolved defaults on a separate
  copy of the stored row. Schedule notifications outside the hook with
  `transaction.on_commit()`.
- If an explicit schema includes a computed column, allow `None` until
  SQL runs. Nova validates the stored result before commit. Keep the primary
  key stable in `post_save` so validation and relationship updates target
  the written row.
- Use `serializer.data` for [DRF update responses](drf.md). Reading omitted
  parent columns adds one SELECT on the writer. Use `update_fields` for a
  later partial save to avoid overwriting a concurrent edit.
- Check [JSON expressions and file names](validation.md) if a hook transforms
  either value. A changed expression result or an invalid name rejects the write.

**RU** Миграция БД не нужна. Перед обновлением проверьте модели с `db_default`
и `GeneratedField`, а также клиентов, которые обновляют часть полей.

- Метод `clean()` должен допускать повторный вызов. Nova проверяет вычисленные
  значения по умолчанию на отдельной копии записанной строки. Планируйте
  уведомления вне метода через `transaction.on_commit()`.
- Если явная схема включает вычисляемый столбец, разрешите `None` до выполнения
  SQL. Nova проверит результат до фиксации транзакции. Сохраняйте первичный
  ключ в `post_save`, чтобы проверка и запись связей относились к той же строке.
- Для [ответа DRF после обновления](drf.md) используйте `serializer.data`.
  Чтение пропущенных столбцов добавляет один SELECT в БД записи. При следующем
  частичном сохранении задайте `update_fields`, чтобы сохранить чужие правки.
- Если обработчики меняют [выражения JSON или имена файлов](validation.md),
  проверьте эти сценарии. При подмене результата выражения или недопустимом
  имени файла Nova отклоняет запись.

### Retrying after a rejected write / Повторная запись после ошибки

**EN** A failed implicit `save()` or `asave()` restores fields that a
`pre_save` or `post_save` receiver loaded. Generated DRF serializers do the
same when `is_valid()` returns false or raises. Fields already read or assigned
by the caller stay loaded. Successful validation and successful saves keep
their existing behavior.

This restores the in-memory projection only. In autocommit mode a `post_save`
error can occur after the database accepts a write. Check the stored row
before retrying, especially for increments. Wrap the operation in
`transaction.atomic()` when a hook failure must roll back the write.
Use `save(update_fields=["title"])` to limit the retry to the intended edit.

**RU** Если неявный `save()` или `asave()` завершился ошибкой, поля, прочитанные
обработчиком `pre_save` или `post_save`, снова становятся отложенными.
Сгенерированные сериализаторы DRF делают то же самое, когда `is_valid()`
возвращает ложное значение или вызывает исключение. Прочитанные или присвоенные
до вызова поля остаются загруженными. Успешные проверки и записи работают как прежде.

Восстанавливается только набор полей в памяти. При автоматической фиксации
ошибка `post_save` возможна уже после записи в БД. Перед повтором проверьте
состояние строки, особенно для счётчиков. Используйте `transaction.atomic()`,
если исключение в сигнале должно отменить запись. Чтобы повторно изменить
только заголовок, вызовите `save(update_fields=["title"])`.

## Upgrading to 0.7.5 / Переход на 0.7.5

### Keeping the target row stable / Защита от записи в другую строку

**EN** No database migration is needed. When updating an existing row, keep
the primary key stable in `clean()` and `pre_save`. Changing it during the
write raises `NovaValidationError` and restores the original key. Generated
DRF serializers return HTTP 400. Choose the intended key before calling
`save()`. For example, generate slugs on creation only and use a separate
editable column for renames.

**RU** Миграция базы данных не нужна. При обновлении строки оставляйте
первичный ключ неизменным в `clean()` и `pre_save`. Если он изменится во
время записи, Nova восстановит прежний ключ и вызовет `NovaValidationError`.
Сгенерированные сериализаторы DRF вернут HTTP 400. Выбирайте ключ до вызова
`save()`. Например, формируйте slug только при создании строки, а для
переименования используйте отдельное поле.

### Retrying a deferred save / Повторное сохранение отложенных полей

**EN** If `save()` or `asave()` fails, a deferred field fetched for validation
because it appeared in `update_fields` becomes deferred again. A retry on the
same object no longer writes that old value over a concurrent edit. A successful
explicit write keeps the requested field loaded as before. Fields you read or
assigned before the call remain loaded. Use `update_fields=["title"]` on retry
if only the title should change.

**RU** Если `save()` или `asave()` завершается ошибкой, отложенное поле,
прочитанное для валидации из-за его присутствия в `update_fields`, снова
становится отложенным. При повторной записи того же объекта прежнее значение
не затирает параллельную правку. После успешной явной записи указанное поле
остаётся загруженным. Поля, прочитанные или изменённые до вызова, также
остаются загруженными. Если нужно обновить только заголовок, при повторной
записи укажите `update_fields=["title"]`.

### Nested validation aliases / Вложенные псевдонимы валидации

**EN** ORM saves and generated DRF serializers reject an active `AliasPath` that
would validate another column instead of the submitted value. This also applies
to indexed paths and optional fields. A missing alias cannot silently replace a
supplied value with a schema default. Put the column name first in
`AliasChoices("amount", AliasPath("metadata", "amount"))` so that the actual
amount wins. Missing paths can still fall back to a later matching key.
Independent paths within JSON inputs remain supported. For schemas that
accept field names, Nova respects `populate_by_name` and, on Pydantic 2.11
or later, an explicit `validate_by_name` setting takes precedence.

**RU** При сохранении через ORM и сгенерированные сериализаторы DRF Nova
отклоняет `AliasPath`, если вместо переданного значения проверялось бы
значение из другой колонки. Это касается и путей с индексами, и необязательных
полей. Отсутствующий псевдоним не позволяет молча подменить переданное значение
умолчанием схемы. Ставьте имя колонки первым в
`AliasChoices("amount", AliasPath("metadata", "amount"))`, чтобы проверять
саму сумму. Если путь отсутствует, по-прежнему можно использовать следующий
подходящий ключ. Независимые пути внутри входных JSON-данных поддерживаются.
Для схем, принимающих имена полей, Nova учитывает `populate_by_name`.
В Pydantic 2.11 и новее явное значение `validate_by_name` имеет приоритет.

## Upgrading to 0.7.4 / Переход на 0.7.4

**EN** No database migration is required. Load the fields that `clean()` changes
before saving a deferred instance. For [validated F() updates](validation.md#f-and-validated-writes),
pass concrete values in `create_defaults` if `update_or_create()` might insert
a row. Test how clients handle [HTTP 400 responses](drf.md#validation-and-persistence)
when the model rejects a write.

**RU** Миграция БД не требуется. Заранее загрузите поля, которые меняет
`clean()`. При [обновлениях с F()](validation.md#f-and-validated-writes)
передайте конкретные значения в `create_defaults`, если `update_or_create()`
может создать строку. Проверьте, как клиенты обрабатывают
[ответ HTTP 400](drf.md#validation-and-persistence) при отказе модели сохранить данные.

**EN** These changes affect `NovaModel.save()` and serializers generated by `to_drf_serializer()`. Test both validation and persistence against your write database. A successful `is_valid()` can still be followed by a rejected write.

**RU** Изменения касаются `NovaModel.save()` и сериализаторов, созданных через `to_drf_serializer()`. Проверяйте и валидацию, и сохранение на той БД, куда приложение пишет данные. Даже после успешного `is_valid()` запись может быть отклонена.

## D14 Deferred fields and replicas / Отложенные поля и реплики

**EN** Calling `save()` on a deferred row loaded with only its primary key raises `NovaValidationError`. Assign a field first and use `save(update_fields=["title"])` to limit the write. When reading from a replica, Nova fetches missing values for validation from the write database. Already loaded fields can still be stale.

**RU** Если у объекта с отложенными полями загружен только первичный ключ, вызов `save()` вызывает `NovaValidationError`. Сначала присвойте значение полю и ограничьте запись через `save(update_fields=["title"])`. Если объект получен с реплики, Nova читает недостающие для проверки значения из БД записи. Уже загруженные поля могут устареть.

## D04 Concurrent changes / Конкурентные изменения

**EN** For implicit partial saves with a Pydantic schema or a custom model `clean()`, Nova checks whether omitted values changed during the write. If the resulting row fails validation, the transaction rolls back. Reload the row and reapply the intended edit. Schedule external effects with `transaction.on_commit()`.

**RU** При неявном частичном сохранении модели со схемой Pydantic или собственным методом `clean()` Nova проверяет, изменились ли пропущенные значения за время записи. Если итоговая строка нарушает правила, транзакция откатывается. Перечитайте строку и заново примените нужную правку. Внешние действия планируйте через `transaction.on_commit()`.

## D01 DRF update fields / Поля обновления DRF

**EN** Generated updates write supplied columns, including values passed to `serializer.save(...)`. Django-managed timestamps and pending foreign keys may also be included. Pass server-side edits explicitly. Review signal handlers that assume a full save, since an empty set of columns skips the parent SQL update and its save signals.

**RU** При обновлении через сгенерированный сериализатор записываются переданные поля, включая аргументы `serializer.save(...)`. В запись также могут попасть автоматические отметки времени и внешние ключи, полученные после присвоения связанного объекта. Явно передавайте изменения с сервера. Проверьте обработчики сигналов. При пустом наборе столбцов Django пропускает обновление родительской строки и сигналы её сохранения.

## D05 Database defaults / Значения по умолчанию из БД

**EN** Nova validates resolved `db_default` values against the persisted row. Unsaved changes to omitted fields stay on the Python object. Include all interdependent changes in `update_fields` and use `refresh_from_db()` when you need the stored state.

**RU** Nova проверяет вычисленные значения `db_default` с учётом фактически записанной строки. Несохранённые изменения пропущенных полей остаются в объекте Python. Включайте все взаимозависимые изменения в `update_fields`. Для чтения сохранённого состояния используйте `refresh_from_db()`.

### Date-scoped uniqueness / Уникальность в пределах даты

**EN** When either side of a `unique_for_date`, `unique_for_month` or
`unique_for_year` check uses `db_default`, Nova checks the resolved row on
the write database before commit. A conflict rolls the write back and raises
`NovaValidationError` with code `unique_for_date`. With `USE_TZ=True`, aware
timestamps use the active time zone for calendar comparisons, including
explicit values near midnight. Review any previous duplicates in that zone.
These model checks alone do not guarantee uniqueness under concurrent writes.
Use a database constraint for that guarantee.

**RU** Если дата или проверяемое поле в `unique_for_date`,
`unique_for_month` или `unique_for_year` получает значение через `db_default`,
Nova проверяет итоговую строку в БД записи до фиксации транзакции.
При совпадении запись откатывается, а `NovaValidationError` содержит код
`unique_for_date`. При `USE_TZ=True` календарные части отметок времени
с часовым поясом определяются в активном часовом поясе, в том числе
для явно переданных значений около полуночи. Проверьте существующие данные
на дубликаты в этом поясе. Для гарантии уникальности при одновременных
записях задайте ограничение на уровне БД.

## D06 Retrying inserts / Повторная вставка

**EN** When Nova rolls back a new row with database defaults, it restores the original key, pending defaults and insert state. Correct the input before retrying. If an `on_commit()` callback fails, check whether the row already exists before retrying. After rolling back your own outer transaction, rebuild the instance.

**RU** Если Nova откатывает вставку с вычисляемыми в БД значениями по умолчанию, она восстанавливает исходный ключ, ожидающие вычисления значения и состояние нового объекта. Перед повтором исправьте данные. При ошибке обработчика `on_commit()` сначала проверьте, успела ли сохраниться строка. После отката внешней транзакции приложения создайте экземпляр заново.

## D02 Primary key changes / Изменение первичного ключа

**EN** Generated DRF updates reject primary key changes with code `immutable`, including overrides passed to `save()`. Omit the key or send its current value. Handle key changes separately with an explicit plan for dependent rows.

**RU** При обновлении сгенерированный сериализатор DRF отклоняет смену первичного ключа с кодом `immutable`, в том числе через аргументы `save()`. Пропустите ключ или передайте текущее значение. Смену ключа выполняйте отдельно с учётом зависимых строк.

## D03 Deleted records / Удалённые записи

**EN** If a row disappears before a deferred update, `save()` and `asave()`
raise `django.db.DatabaseError` as Django does. This covers implicit updates
with loaded non-key fields, nonempty `update_fields` and `force_update=True`.
When Nova discovers the deletion while loading deferred fields, the original
`Model.DoesNotExist` is available as `__cause__`. Catch `DatabaseError`
outside the transaction and check the current state before retrying. A
standalone `refresh_from_db()` still raises `Model.DoesNotExist`.

A plain `save()` on a fully loaded instance can recreate a deleted row through
Django's fallback insert. To prevent that, specify the columns to update, for
example `save(update_fields=["title"])`, or use `force_update=True`. Validated
`F()` updates already require an existing row.

**RU** Если строку удалили до обновления объекта с отложенными полями,
`save()` и `asave()` вызывают `django.db.DatabaseError`, как в Django.
Это относится к неявному обновлению с загруженными неключевыми полями,
непустому `update_fields` и `force_update=True`. Если Nova обнаружила
удаление при чтении отложенных полей, исходное исключение
`Model.DoesNotExist` доступно в `__cause__`. Перехватывайте `DatabaseError`
за пределами транзакции и проверяйте состояние строки перед повтором.
Отдельный вызов `refresh_from_db()` по-прежнему вызывает `Model.DoesNotExist`.

Обычный `save()` полностью загруженного объекта может заново вставить
удалённую строку по правилам Django. Чтобы избежать этого, укажите столбцы
для обновления, например `save(update_fields=["title"])`, или передайте
`force_update=True`. Для проверяемых обновлений с `F()` уже требуется
существующая строка.

**EN** DRF checks that the parent still exists on the write database, including for updates that only change links. It requests a row lock where supported. Handle `missing_instance` as a stale update and ask the client to refresh before retrying.

**RU** DRF проверяет наличие родительской строки в БД записи, даже если меняются только связи. Если СУБД поддерживает блокировку строк, DRF запрашивает её. При коде `missing_instance` сообщите клиенту об устаревших данных и предложите перечитать их перед повторной попыткой.

## D07 Selected M2M objects / Выбранные объекты M2M

**EN** At save time, generated M2M fields that accept primary keys look up the selected rows again through the filtered queryset on the write database and request locks where supported. Keep access filters on that queryset. Handle deleted, excluded or changed targets by refreshing the choices and validating again.

**RU** При сохранении сгенерированные поля M2M, принимающие первичные ключи, повторно получают выбранные строки через отфильтрованный queryset в БД записи и запрашивают блокировки, если они доступны. Сохраните фильтры доступа в этом queryset. Если объект удалён, исключён фильтром или изменён, обновите варианты выбора и повторите проверку.

## D08 Validation aliases / Псевдонимы для валидации

**EN** Nova rejects ambiguous input keys shared by schema fields, including direct string alternatives in `AliasChoices`. Give each field a distinct input key. Use `serialization_alias` if only the output name needs to change. Pydantic versions before 2.11 ignore `validate_by_alias=False`, so Nova still checks aliases on those versions.

**RU** Nova отклоняет неоднозначные входные ключи, которые могут использовать несколько полей схемы, включая строковые варианты в `AliasChoices`. Назначьте каждому полю отдельный входной ключ. Для переименования только на выходе используйте `serialization_alias`. Версии Pydantic до 2.11 игнорируют `validate_by_alias=False`, поэтому Nova продолжает проверять псевдонимы на этих версиях.

## D09 Values modified by clean() / Изменения в clean()

**EN** Nova rechecks values replaced by `clean()` and mutable containers such as JSON dictionaries. Django field checks still run with `strict_validation=False`. Strict mode also reapplies the Pydantic schema. Make normalization repeatable and test the final values.

**RU** Nova повторно проверяет значения, заменённые в `clean()`, и изменяемые контейнеры, например словари JSON. Проверки полей Django действуют и при `strict_validation=False`. В строгом режиме повторно применяется схема Pydantic. Убедитесь, что повторная нормализация даёт тот же результат, и проверьте итоговые значения.

## D13 Calendar dates / Календарные даты

**EN** Validation of a `datetime` assigned to a `DateField` uses Django's date conversion. With time zones enabled, an aware timestamp may fall on a different day in the default time zone. Send a `date` for calendar dates and use `DateTimeField` for instants.

**RU** При присвоении `datetime` полю `DateField` валидация использует преобразование даты Django. При включённой поддержке часовых поясов время с указанием пояса может соответствовать другому дню в часовом поясе по умолчанию. Для календарной даты передавайте `date`, а для момента времени используйте `DateTimeField`.

## D10 JSON key collisions / Совпадение ключей JSON

**EN** Inserts and full or deferred saves reject duplicate JSON keys after encoding, including nested objects. For example, integer `1` and string `"1"` encode to the same key. Check for collisions before converting keys to strings, then resolve conflicting values explicitly.

**RU** При вставке и сохранении полностью или частично загруженной модели Nova отклоняет дублирующиеся после кодирования ключи JSON, включая вложенные объекты. Например, число `1` и строка `"1"` дают одинаковый ключ. Проверьте совпадения до преобразования ключей в строки и явно разрешите конфликты значений.

## D11 Atomic batch creation / Атомарное создание записей

**EN** Generated `many=True` creates run in a transaction on the write database. A failure in a later item rolls back earlier inserts in that transaction. Retry the whole batch after correction. If partial success is required, submit independent operations. External services and file storage need separate handling.

**RU** При создании через сгенерированный сериализатор с `many=True` пакет записывается в одной транзакции в БД записи. Ошибка следующего элемента откатывает предыдущие вставки этой транзакции. После исправления повторите весь пакет. Если нужен частичный успех, отправляйте независимые операции. Внешние сервисы и файловое хранилище требуют отдельной обработки.

## D12 Foreign key lookups / Поиск по внешним ключам

**EN** Generated DRF foreign key fields resolve primary keys and `to_field` values on the destination database while retaining queryset filters. Verify that your write router selects the intended database and that each allowed target exists there. Check custom relation fields separately.

**RU** Сгенерированные поля внешних ключей DRF ищут первичные ключи и значения `to_field` в целевой БД с сохранением фильтров queryset. Убедитесь, что маршрутизатор записи выбирает нужную БД и допустимые связанные объекты есть в ней. Отдельно проверьте собственные поля связей.

## D15 Existing M2M links / Сохранённые связи M2M

**EN** When validating an existing model against a schema with defaulted M2M fields, Nova loads the stored links from the write database unless a selection was proposed. A filtered prefetch cannot hide these links. Required fields still need explicit selections. Standalone `to_pydantic()` is unchanged. Route direct `.add()`, `.set()` and through-table writes through application validation because they bypass the parent’s `save()`.

**RU** При проверке существующей модели по схеме с полями M2M, имеющими значения по умолчанию, Nova читает сохранённые связи из БД записи, если новый набор не передан. Фильтр предварительной загрузки не скрывает эти связи. Обязательные поля по-прежнему требуют явного выбора. Поведение отдельного вызова `to_pydantic()` сохранено. Проверяйте в приложении прямые вызовы `.add()`, `.set()` и запись в промежуточную таблицу, поскольку они обходят `save()` родительской модели.

### Direct manager writes / Прямая запись через менеджер

**EN** For an existing article with a defaulted `tags` schema field, this application service validates the actual links inside the same transaction. Pass a permission-filtered parent queryset and a list of already authorized tag objects from the same database. Use the same lock order for all writers. Empty `update_fields` runs Nova validation without issuing a parent update. Catch validation errors outside the transaction. Schedule any side effects of `m2m_changed` with `transaction.on_commit()`.

**RU** Если в схеме статьи есть поле `tags` со значением по умолчанию, этот пример проверяет записанные связи в той же транзакции. Передавайте выборку статей с учётом прав доступа и список уже разрешённых объектов тегов из той же БД. Во всех местах записи соблюдайте один порядок блокировок. Пустой `update_fields` запускает валидацию Nova без обновления родительской строки. Обрабатывайте ошибку за пределами транзакции. Внешние действия в обработчиках `m2m_changed` планируйте через `transaction.on_commit()`.

```python
from django.db import transaction


def change_tags(articles, pk, tags, *, using, append):
    with transaction.atomic(using=using):
        article = articles.using(using).select_for_update().get(pk=pk)
        if append:
            article.tags.add(*tags)
        else:
            article.tags.set(tags)
        article.save(using=using, update_fields=[])
```

## Rules that depend on database defaults / Правила для значений из БД

**EN** A model hook can request a declared `db_default` by assigning a pending
default during `clean()`. Nova checks the resolved value and calls the model's
custom `clean()` again on a separate copy of the stored row before commit.
Defer comparisons that need a concrete value while the attribute is a Django
`DatabaseDefault`. Keep the hook idempotent and free of external side effects.
A rejected rule or a new change to a stored column on this second pass rolls
back the write. Use `transaction.on_commit()` outside the hook for notifications.

**RU** В методе `clean()` можно присвоить полю ожидающее вычисления значение
объявленного `db_default`. Перед фиксацией Nova проверит результат и повторно
вызовет пользовательский `clean()` на отдельной копии записанной строки.
Пока в поле находится `DatabaseDefault`, отложите сравнения, требующие
конкретного значения. Повторный вызов не должен менять результат или вызывать
внешние действия. Если проверка не проходит или повторный вызов меняет
значение столбца, запись откатывается. Для уведомлений используйте
`transaction.on_commit()` вне этого метода.

## Generated columns / Вычисляемые столбцы

**EN** When an explicit Pydantic schema includes a Django `GeneratedField`,
Nova validates the row read from the write database after INSERT or UPDATE
inside the same transaction. This applies to partial writes and expression
updates. A failed limit rolls back the write and the generated DRF serializer
reports HTTP 400. A successful write refreshes loaded computed attributes.
Fields deferred on the original instance stay deferred. A date-scoped
uniqueness rule on the computed column uses its stored result. If a
`post_save` receiver redirects the primary key before the read, Nova
rejects the write and rolls back the transaction.

For a computed result that is unavailable before SQL, declare the schema
field as nullable, for example `total: int | None = Field(default=None, le=10)`.
Skip comparisons with that result while it is `None`. Make the validator
safe to run again after SQL. The final check uses one SELECT, shared with
any pending database defaults. Disabling `strict_validation` disables this
Pydantic check. Use a database constraint to cover writes outside Nova.

**RU** Если в явной схеме Pydantic указан столбец Django `GeneratedField`,
Nova после INSERT или UPDATE читает строку из БД записи и проверяет её в той
же транзакции. Проверка действует при частичных обновлениях и записи
выражений. При нарушении ограничения транзакция откатывается, а созданный
Nova сериализатор DRF возвращает HTTP 400. После успешной записи загруженные
вычисляемые атрибуты обновляются. Отложенные поля остаются отложенными.
Уникальность вычисляемого столбца в пределах даты проверяется по сохранённому
значению. Если обработчик `post_save` меняет первичный ключ перед чтением
результата, Nova отклоняет запись и откатывает транзакцию.

Для результата, неизвестного до выполнения SQL, разрешите `None`, например
`total: int | None = Field(default=None, le=10)`. Отложите сравнения с
результатом, пока он равен `None`. Валидатор должен допускать повторный
вызов после записи. Итоговая проверка использует один SELECT совместно
с проверкой ожидающих вычисления значений по умолчанию. При отключении
`strict_validation` проверка Pydantic не выполняется. Для записей в обход
Nova задайте ограничение на уровне БД.
