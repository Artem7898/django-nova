# Django Nova 0.7.3

## Upgrading from 0.7.2 / Переход с 0.7.2

Test the write paths and database aliases your application uses on a copy of
its data. Check existing collations before changing a unique index and plan
for a cold ORM cache. The public migration helper signature is unchanged.

На копии данных проверьте операции записи и маршрутизацию между базами
приложения. До изменения уникальных индексов проверьте правила сравнения
столбцов. Запланируйте повторное заполнение кэша ORM. Публичная сигнатура
помощника миграций сохранена.

## Development environments / Среда разработки

Run `uv sync --locked --all-extras --dev` to install Docutils 0.23.2 for
Twine. If you maintain your own development lock, require Docutils 0.23.1
or later to address CVE-2026-144963 and CVE-2026-144966. Installing Django
Nova in an application does not require Docutils.

Выполните `uv sync --locked --all-extras --dev`, чтобы установить Docutils
0.23.2 для Twine. Если вы ведёте собственный lock-файл для разработки,
задайте минимум 0.23.1 для устранения CVE-2026-144963 и CVE-2026-144966.
Для установки Django Nova в приложение Docutils не требуется.

## Write database for nested relations (C-N1)

**EN**  When validating nested foreign keys and one-to-one links, `save()` and `asave()` now fetch persisted related values on the write database, including `to_field` joins and partial updates. Deferred keys on an existing row are read from the same database. Save changed parents first. This can add reads even for a cached relation. Standalone `to_pydantic()` still reflects the in-memory draft.

**RU**  При проверке вложенных внешних ключей и связей один к одному `save()` и `asave()` читают сохранённые данные из БД записи. Это касается и `to_field`, и частичного обновления. Отложенные ключи существующей строки загружаются из той же БД. Сначала сохраните изменения родительской записи. Возможны дополнительные запросы даже при загруженной связи. Отдельный вызов `to_pydantic()` по-прежнему отражает состояние черновика в памяти.

## Atomic relation updates (DN72-01)

**EN**  Generated DRF M2M fields resolve request keys and save overrides on the parent's write database. Save the parent and links on a single database, so a rejected relation rolls back both. Refresh in-memory instances after rollback.

**RU**  Автоматические поля M2M в DRF разрешают ключи запроса и аргументов `save()` в базе записи родителя. Храните родителя и связи в одной БД для общего отката. После отката перечитайте объект из БД.

## Prefetch routing (DN72-05)

**EN**  In `.auto()` and `.apply_plan()`, an unbound `Prefetch` on a planned path inherits the nearest explicit database alias. Keep `.using("default")` on the related queryset if you intentionally read that relation from the primary while the root uses a replica. Filters, annotations and `to_attr` are preserved.

**RU**  В `.auto()` и `.apply_plan()` объект `Prefetch` без привязки к БД на пути из плана наследует ближайший явно заданный алиас. Если корневая выборка идёт с реплики, а связь нужно читать из основной БД, оставьте `.using("default")` на вложенном запросе. Фильтры, аннотации и `to_attr` сохраняются.

## Wrapped primary keys (DN72-02)

**EN**  Integer-key checks now apply to `TypedField` and relational primary keys, including `OneToOneField`. Send exact whole numbers or integer text. UUID and text keys keep their own identity.

**RU**  Проверка целых ключей распространяется на `TypedField` и ключи-ссылки, включая `OneToOneField`. Передавайте целые числа или их целочисленную запись. UUID и строковые идентификаторы сохраняют исходное значение.

## Batch overrides (DN72-03)

**EN**  For `many=True`, `save(tags=...)` now resolves the shared selection once, before inserting any rows. Handle DRF `ValidationError` for invalid or missing keys and keep a batch on one database.

**RU**  Для `many=True` вызов `save(tags=...)` проверяет общий набор связей один раз до первой вставки. Обрабатывайте `ValidationError` от DRF при неверных и отсутствующих ключах. Используйте одну БД для пакета.

## Final link selection (DN72-04)

**EN**  PATCH validates omitted projected M2M links from the write database without adding them to `validated_data`. A save override affecting a projected field revalidates the merged rule for every item. Generated fields count distinct stored links for list constraints. Pass `[]` explicitly to clear an optional relation.

**RU**  PATCH проверяет пропущенные связи M2M из базы записи, сохраняя их вне `validated_data`. Переопределение поля схемы в `save()` повторно проверяет итоговые данные каждого объекта. При проверке длины списка автоматически созданные поля учитывают число уникальных связей. Для очистки необязательной связи передайте `[]` явно.

## Integer foreign keys (DN72-09)

**EN**  For foreign keys targeting integer columns, send an integer, an exact whole number in range, or signed decimal digits with optional outer whitespace. Nova checks the original value before looking up the row. Replace boolean IDs, fractions and decimal strings such as `"1.0"`. A text `to_field` keeps its own rules.

**RU**  Если внешний ключ ссылается на целочисленный столбец, передавайте целое число, точное значение без дробной части в допустимом диапазоне или цифры с необязательным знаком и пробелами по краям. Nova проверяет значение до поиска строки. Замените логические значения, дроби и строки вида `"1.0"`. Для текстового `to_field` действуют прежние правила.

## Proxy invalidation (DN72-06)

**EN**  Bulk writes such as `Proxy.objects.update(...)` still bypass save signals. After a successful commit call `cache.invalidate_model(Proxy._meta.label_lower, db=alias)`. Nova resolves registered proxy labels to their concrete table, including sibling proxies and joins. Use a fully qualified label if several apps have the same model name.

**RU**  Массовые операции вроде `Proxy.objects.update(...)` по-прежнему обходят сигналы сохранения. После успешной фиксации вызовите `cache.invalidate_model(Proxy._meta.label_lower, db=alias)`. Nova определит таблицу зарегистрированной прокси-модели и сбросит зависимые выборки, включая другие прокси и соединения. Если имена моделей в приложениях совпадают, используйте полное имя с меткой приложения.

## Related managers (DN72-07)

**EN**  A reverse FK manager such as `author.articles.all()` retains the caller's live parent object. Nova bypasses the result cache for such model rows. If you need cacheable independent rows, query `Article.objects.filter(author_id=author.pk)`.

**RU**  Обратный менеджер внешнего ключа, например `author.articles.all()`, сохраняет привязку к текущему объекту родителя. Nova обходит кэш для таких экземпляров моделей. Чтобы кэшировать независимую выборку, используйте `Article.objects.filter(author_id=author.pk)`.

## Result keys and rollout (DN72-08)

**EN**  The ORM result namespace moves from `nova:qs:v5` to `nova:qs:v6`. Keys include the result type and requested column names in order, even for identical SQL. Expect a cold cache at rollout. Let old entries expire under their TTL. No global flush or database migration is required.

**RU**  Для результатов ORM используется пространство ключей `nova:qs:v6` вместо `nova:qs:v5`. Ключ учитывает тип результата, имена и порядок запрошенных полей даже при одинаковом SQL. При развёртывании предусмотрите повторное заполнение кэша. Старые записи можно оставить до истечения TTL. Полная очистка и миграция БД не требуются.

## Column collation (MG-01)

**EN**  `TypedField` preserves the inner field’s `db_collation` for new columns, alterations and PostgreSQL index selection. Upgrading the package alone cannot repair existing DDL. Inspect the real column and indexes, identify and resolve duplicates under the target collation before rebuilding any unique index, and test rollback on a copy. Where migration state already says the desired collation, use a reviewed corrective migration, e.g. `SeparateDatabaseAndState` to align state with the actual column followed by `AlterField`. SQLite `nocase` and PostgreSQL `C` have different semantics. Choose a collation installed on your server.

**RU**  `TypedField` сохраняет `db_collation` внутреннего поля при создании и изменении столбца, а также при выборе индекса PostgreSQL. Обновление пакета не исправит существующую схему. Проверьте столбец и индексы в самой БД, найдите и устраните дубли по целевым правилам сравнения до перестроения уникального индекса. Проверьте откат на копии. Если в истории миграций уже указано нужное правило, подготовьте отдельную миграцию. Например, выровняйте состояние с фактическим столбцом через `SeparateDatabaseAndState`, затем примените `AlterField`. В SQLite `nocase` и PostgreSQL `C` сравнение различается. Выберите правило, доступное на вашем сервере.

## Admin aliases (C-N2)

**EN**  Submit Django field names in generated admin forms. A string input alias such as `Field(alias="displayName")` is applied internally. Field errors appear under the original name and unknown paths become non-field errors.

**RU**  В сгенерированных формах администратора используйте имена полей Django. Строковый псевдоним вроде `Field(alias="displayName")` применяется внутри формы. Ошибки появятся у исходного поля, неизвестные пути попадут в общие ошибки формы.

## Timed failures (C-N3)

**EN**  When a timed operation raises, a failing metrics exporter can no longer mask that exception. The exporter still runs. After a successful operation, exporter failures still propagate to the caller.

**RU**  Если измеряемая операция завершается исключением, вызывающий код получит именно его, даже если экспорт метрики тоже завершится ошибкой. После успешной операции ошибка экспортёра по-прежнему передаётся вызывающему коду.

## Admin error privacy (SEC-01)

**EN**  Generated admin forms return generic validation messages. Use the field or `non_field_errors()` to locate the failure. Keep service details out of public responses and handle diagnostics inside your validator.

**RU**  Формы администратора возвращают безопасные сообщения. Для определения места ошибки используйте поле или `non_field_errors()`. Обрабатывайте диагностику внутри валидатора и не выводите подробности работы сервисов в публичные ответы.

## Task errors (DN72-16)

**EN**  The asyncio worker classifies exceptions by their actual type. Unknown exceptions report `Exception`. Existing retries, terminal status and subsequent tasks work even when accessing the exception's `__class__` would raise.

**RU**  Воркер asyncio определяет категорию исключения по его фактическому типу. Для неизвестных типов возвращается `Exception`. Повторы, завершение и обработка следующей задачи работают, даже если обращение к `__class__` вызывает ошибку.

## Overlapping prefetches (DN72-12)

**EN**  When a supplied queryset already prefetches a branch, Nova plans overlapping child paths there. Keep your nested `prefetch_related()` and any filters. A `to_attr` destination remains separate from the regular relation.

**RU**  Если вложенная выборка уже загружает связь, Nova объединяет пересекающиеся пути внутри неё. Можно оставить вложенный `prefetch_related()` и фильтры. Имя, заданное через `to_attr`, остаётся отдельным от обычной связи.

## Partial JSON updates (DN72-13)

**EN**  Partial saves now raise `NovaValidationError` for duplicate JSON object keys at any depth after encoding, including collisions introduced by `clean()`. Normalize keys before writing, e.g. resolve the values for `1` and `"1"` explicitly. An ordinary reordering of unique object keys remains valid.

**RU**  При частичной записи Nova выдаёт `NovaValidationError`, если после кодирования ключи JSON совпадают на любой глубине, в том числе после `clean()`. Заранее устраните коллизии, например явно выберите значение для ключей `1` и `"1"`. Перестановка уникальных ключей объекта остаётся допустимой.

## Manual transactions (DN72-14)

**EN**  Prefer `transaction.atomic(using=alias)` with Django autocommit enabled. For manual commits, Django rejects `on_commit()` outside an atomic block. Nova now logs the affected model and database instead of raising after SQL. After each successful `transaction.commit(using=alias)`, call `cache.invalidate_model(Model._meta.label_lower, db=alias)` for every affected table, including through tables, on each cache in use. Do this before allowing cached reads. Skip invalidation after rollback. Omitting this step can serve stale data until expiry.

**RU**  Предпочтительнее `transaction.atomic(using=alias)` при включённом автоматическом подтверждении транзакций Django. В ручном режиме Django запрещает `on_commit()` вне атомарного блока. Теперь Nova записывает в журнал имя модели и алиас БД без исключения после выполнения SQL. После каждого успешного `transaction.commit(using=alias)` вызовите `cache.invalidate_model(Model._meta.label_lower, db=alias)` для всех затронутых таблиц, включая промежуточные, в каждом используемом кэше. Сделайте это до чтения из кэша. При откате инвалидация не нужна. Без явного сброса устаревшие данные могут оставаться в кэше до истечения TTL.

## Required relations (DN72-10)

**EN**  Required nested M2M lists now reach Nova's model validation during DRF create and update. The pending selection is scoped to a single instance and cleared on failure. Keep custom manager `create(**kwargs)` implementations forwarding model arguments. Direct ORM saves have no pending selection.

**RU**  Обязательные вложенные списки M2M передаются в проверку модели при создании и обновлении через DRF. Данные доступны одному экземпляру и очищаются даже при ошибке. Пользовательский метод менеджера `create(**kwargs)` должен передавать аргументы модели дальше. Прямое сохранение через ORM не получает отложенный набор связей.

## Database defaults (DN72-15)

**EN**  Django `db_default` values are omitted from generated schema inputs until the database resolves them. Use `model_dump(exclude_unset=True)` for draft DTOs. A Python `default` still takes precedence and explicit values, including nulls, follow the declared field rules. A custom schema must permit omission to use a database default. Nova checks resolved values inside the transaction and rolls back rejected writes. Keep external effects of save signals in `transaction.on_commit()`. Custom `clean()` still runs before SQL and must handle Django’s `DatabaseDefault` placeholder.

**RU**  Пока БД не вычислит `db_default`, Nova пропускает поле на входе автосхемы. Для черновиков используйте `model_dump(exclude_unset=True)`. Приоритет по-прежнему у `default` Python, а явно переданные значения, включая null, проверяются по правилам поля. Для применения значения из БД пользовательская схема должна разрешать пропуск поля. Nova проверяет результат внутри транзакции и откатывает запись при ошибке. Внешние действия в обработчиках сигналов выполняйте через `transaction.on_commit()`. Ваш `clean()` по-прежнему запускается до SQL и должен учитывать маркер Django `DatabaseDefault`.

## Saved instances (DN72-11)

**EN**  When passing model instances to `save(tags=...)`, use objects from the write database. Integer keys left as text by `bulk_create` are compared numerically. Validation uses the stored rows, leaving unsaved changes on your objects untouched. Django still parses UUID and text keys.

**RU**  Для `save(tags=...)` передавайте экземпляры из базы записи. Целые ключи, оставшиеся строками после `bulk_create`, сравниваются как числа. Проверка использует строки из БД и не меняет несохранённые данные переданных объектов. UUID и текстовые ключи по-прежнему обрабатывает Django.

## Custom relation fields (DN72-17)

**EN**  A custom `ManyRelatedField` subclass now owns its input parser. If it accepts CSV or other formats, check each token before resolving keys and restrict its queryset to the intended database. The generated serializer still validates the resolved selection against Pydantic.

**RU**  За разбор ввода пользовательского подкласса `ManyRelatedField` отвечает сам подкласс. Для CSV и других форматов проверяйте каждый элемент до поиска ключей и задайте нужную базу в queryset. Созданный сериализатор по-прежнему проверяет полученный набор связей через Pydantic.
