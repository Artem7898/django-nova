# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Added

- Experimental FastAPI MCP integration in `nova.ecosystem.mcp`. The optional `mcp` extra provides authenticated list tools with per-caller row filters, bounded pages and explicit Pydantic projections.
- Экспериментальная интеграция FastAPI MCP в `nova.ecosystem.mcp`. Отдельный набор `mcp` добавляет инструменты чтения с аутентификацией, фильтрацией строк для каждого клиента, ограничением размера страницы и явной схемой Pydantic.

## [0.7.6] - 2026-12-26

### Fixed

- Validate decimal expressions at the target scale on PostgreSQL and accept exact SQLite results with extra trailing zeros.
- При проверке десятичных выражений учитывается масштаб целевого столбца PostgreSQL. В SQLite допустимы точные результаты с лишними нулями в конце дробной части.

- Generated FastAPI list endpoints join nested foreign keys and one-to-one relations without fetching unused collections.
- Сгенерированные списки FastAPI загружают вложенные внешние ключи и связи «один к одному» через JOIN без лишних запросов к коллекциям.

- A deferred ORM update of a deleted row raises Django's `DatabaseError` in both `save()` and `asave()`. The failed validation read remains available as the cause.
- При обновлении удалённой строки объекта с отложенными полями `save()` и `asave()` вызывают `DatabaseError`, как в Django. Исходная ошибка чтения доступна в `__cause__`.

- Generated DRF serializers report `missing_instance` (HTTP 400) when a deleted parent prevents reading a deferred field during validation.
- Если из-за удаления объекта не удалось прочитать отложенное поле при валидации, сгенерированный сериализатор DRF возвращает `missing_instance` (HTTP 400).

- DRF rolls back relationship updates if a `post_save` receiver redirects the instance to a different primary key.
- DRF откатывает обновление связей, если обработчик `post_save` меняет первичный ключ объекта.

- Restore deferred fields after failed model signals and rejected DRF validation so a later retry does not overwrite a concurrent edit.
- После исключения в сигнале модели или отказа валидации DRF прочитанные отложенные поля снова становятся отложенными. Повторная запись сохраняет параллельную правку.

- Reject JSON expression changes in validation hooks and roll back changed results, including nested numeric and Boolean substitutions.
- Nova отклоняет изменение JSON в выражениях при валидации и откатывает запись при подмене результата, включая вложенные числа и логические значения.

- Recheck defaults introduced by `clean()` and enforce model rules against the stored row before commit.
- Nova проверяет назначенные в `clean()` значения по умолчанию и правила модели на записанной строке до фиксации транзакции.

- Accept unchanged composite key components in DRF updates and keep them out of SQL assignments.
- При обновлении через DRF неизменённые компоненты составного ключа принимаются и исключаются из SQL-присваиваний.

- Check date-scoped uniqueness after database defaults resolve. Use the active time zone for aware timestamps.
- Проверка уникальности по дате учитывает вычисленные БД значения и активный часовой пояс для дат со временем.

- Revalidate file names changed in place by model cleaning before writing uploads or database rows.
- При изменении имени файла в методе clean() Nova повторно проверяет его до записи в хранилище и БД.

- Validate generated columns in explicit schemas against the persisted row and roll back rejected writes.
- Вычисляемые столбцы из явной схемы проверяются по записанной строке, при отказе изменения откатываются.

- Read omitted response columns from the write database on DRF updates while preserving local drafts.
- При обновлении через DRF пропущенные столбцы ответа читаются из БД записи. Локальные несохранённые изменения остаются на исходном объекте.

## [0.7.5] - 2026-12-25

### Fixed

- Admin pages retain built-in form and table settings when serialized.
- При сериализации страниц админки сохраняются настройки полей и таблиц.
- `to_strawberry_type()` raises `ValueError` when given both `model_cls` and `schema`.
  Pass the schema alone to keep the previous selection.
- При одновременной передаче `model_cls` и `schema` функция `to_strawberry_type()`
  вызывает `ValueError`. Для прежнего результата передайте только `schema`.
- Reject primary key changes inside validation or pre-save signals for existing rows.
- При обновлении строки запрещена смена первичного ключа во время валидации или в сигнале `pre_save`.
- Restore the deferred field set after a failed explicit update, including async saves.
- После неудачного явного обновления восстанавливается набор отложенных полей, в том числе при `asave()`.
- Reject Pydantic aliases that would mask a supplied column value during validation.
- Nova отклоняет псевдонимы Pydantic, которые скрывают переданное значение колонки при валидации.
- Preserve omitted optional booleans and many-to-many links on HTML PUT in generated DRF serializers.
- При HTML PUT сгенерированные сериализаторы DRF сохраняют пропущенные необязательные логические поля и связи M2M.

## [0.7.4] - 2026-12-24

### Fixed

- Generated DRF serializers return HTTP 400 for rejected model saves, including
  list and many-to-many writes. See [save errors](docs/drf.md).
- При отказе валидации модели сгенерированные сериализаторы DRF возвращают
  HTTP 400, в том числе для списков и связей M2M. См. [ошибки сохранения](docs/drf.md).
- Validation reads during `save()` and `asave()` no longer overwrite concurrent
  changes to deferred columns. Load fields changed by `clean()` before saving.
- При `save()` и `asave()` чтение отложенных полей для валидации больше
  не затирает параллельные изменения. Загрузите поля, изменяемые в `clean()`,
  перед сохранением.
- Existing rows accept local `F()` references and numeric addition, subtraction
  and multiplication in validated saves and updates via `update_or_create()`.
  See [expression rules](docs/validation.md#f-and-validated-writes).
- При обновлении через `save()`, `asave()` и `update_or_create()` можно
  использовать локальные ссылки `F()`, сложение, вычитание и умножение.
  См. [правила валидации](docs/validation.md#выражения-f-при-сохранении).
- Generated DRF updates preserve omitted columns, reject primary key changes
  and missing rows, and check related objects on the write database. List
  creation now rolls back the entire batch on that database.
- При обновлении через DRF Nova сохраняет пропущенные поля, отклоняет смену
  первичного ключа и запись в удалённую строку, проверяет связи в БД записи.
  При ошибке создания откатывается весь пакет в этой БД.
- ORM validation now checks deferred writes, database defaults, stored M2M
  links, cleaned values, dates, ambiguous aliases and JSON key collisions.
  See the [migration guide](docs/orm-integrity.md) before upgrading.
- В ORM исправлены проверки отложенных полей, значений из БД, сохранённых
  связей M2M, результатов `clean()`, дат, псевдонимов и совпадений ключей
  JSON. Перед обновлением прочитайте [руководство по переходу](docs/orm-integrity.md).

### Performance

- A nested schema reuses a fresh foreign key lookup on the write database
  for a matching unrestricted existence check within one validation pass.
- При проверке вложенной схемы Nova повторно использует результат чтения
  связанной строки из БД записи для проверки существования без дополнительных
  условий в рамках одного прохода валидации.

## [0.7.3] - 2026-12-23

### Security

- Updated the development lock to Docutils 0.23.2 and required at least 0.23.1
  in the development group for installations without the lock. This resolves
  [CVE-2026-144963](https://github.com/advisories/GHSA-c3cf-rq9c-2hg9) and
  [CVE-2026-144966](https://github.com/advisories/GHSA-v94f-35v7-v735)
  in the tooling used to render package descriptions.
- Для подготовки описаний пакета в среде разработки зафиксирован Docutils
  0.23.2. При установке без lock-файла требуется версия 0.23.1 или новее.
  Обе уязвимости устранены без изменения зависимостей приложений.

### Changed

- Generated DRF serializers and the opt-in import widget now accept whole
  `float` values with `abs(value) < 2**53` and exact whole `Decimal` values
  for integer many-to-many keys. Fractional values still fail validation.
  String handling is unchanged. See the [input rules](docs/drf.md#integer-many-to-many-keys).
- Для целочисленных ключей M2M сгенерированные сериализаторы DRF и виджет
  импорта Nova теперь принимают `float` без дробной части при `abs(value) < 2**53`
  и точные целые значения `Decimal`. Дробные значения по-прежнему отклоняются.
  [Правила обработки строк](docs/drf.md#целочисленные-ключи-связей-многие-ко-многим) не изменились.

### Fixed

- Added a precise type signature for Django's `AddField` constructor in
  `AddFieldConcurrently`. Pyright now checks the call without warnings.
- Уточнены типы конструктора Django `AddField` в `AddFieldConcurrently`.
  Предупреждение Pyright устранено, поведение миграций сохранено.
- Nested validation and relation writes use the destination database. Review
  [the upgrade notes](docs/upgrade-0.7.3.md) before deploying.
- Проверка вложенных объектов и запись связей используют целевую БД.
  Перед развёртыванием прочтите [инструкцию](docs/upgrade-0.7.3.md).
- Cache keys distinguish projections. Related managers preserve their own
  parent and explicit proxy invalidation reaches the concrete table.
- Ключи кэша различают проекции. Связанные выборки сохраняют своего родителя,
  а явная инвалидация прокси учитывает конкретную таблицу.
- `TypedField` preserves column collation. Inspect existing unique indexes
  and [plan any corrective migrations](docs/migrations.md).
- `TypedField` сохраняет правила сравнения столбца. Проверьте существующие
  уникальные индексы и [спланируйте миграции](docs/migrations.md).
- DRF validates integer references and final M2M selections, including batch
  overrides. Admin forms respect aliases and hide internal errors.
- Partial saves reject ambiguous JSON keys. Generated schemas support database
  defaults. Timers and workers preserve application failures.
- DRF проверяет целочисленные ссылки и итоговый набор M2M, включая пакетную
  запись. Формы администратора учитывают псевдонимы и скрывают детали ошибок.
- Частичная запись отклоняет неоднозначные ключи JSON. Автосхемы поддерживают
  значения по умолчанию из БД. Таймеры и воркеры сохраняют ошибки приложения.

## [0.7.2] - 2026-12-21

### Overview

Django Nova 0.7.2 fixes relation updates, partial saves, reads from replicas,
cache invalidation and background task handling. No schema migration is
required. See the [upgrade guide](docs/upgrade-0.7.2.md).

В Django Nova 0.7.2 исправлены обновление связей, частичное сохранение,
чтение с реплик, сброс кэша и обработка фоновых задач. Миграция схемы
не требуется. См. [инструкцию по переходу](docs/upgrade-0.7.2.md).

### Changed

- For writable many-to-many fields with integer primary keys, generated DRF
  serializers check input and explicit `save()` overrides before writing.
  They reject fractional and blank keys. On PATCH, omit the field to keep
  existing links or send `[]` to clear them when the field allows it.
  Imports can opt into the private `IntegerManyToManyWidget` adapter for
  `django-import-export`. The default third-party widget is unchanged.
- The database router picks up configured aliases after early imports. Foreign
  key checks use the write database. Automatic relation plans respect explicit
  aliases and custom prefetch querysets, load reverse accessors and relations
  inside collections, and account for inherited tables and wide projections.
  Existing joins retain their selected fields (R01, R02, R10, R12–R14, R18).
- Strict model validation and DRF agree on nested primary keys and omit raw
  validation messages. Scalar writes use explicitly supplied input fields.
  Partial saves isolate mutable field values and ignore JSON object key order
  (R03, R06, R08, R09, R11).
- Remote ORM caching bypasses initialization hooks. Proxy writes invalidate
  reads of the same underlying table. Cache operations tolerate failed trace
  attributes. Redis clients preserve binary values, shared async pools honor
  health checks, and closing a shared client disconnects its owned pool
  (R04, R05, R15, R16, R19, R21).
- Decorated tasks preserve declared keyword arguments. Invalid scheduling
  options fail before submission. Failed timers and optional name lookups
  no longer stop a worker (R07, R17, R20).
- The Django tracing switch applies at call time. The shared cache installation
  example includes both clients. DRF tests restore Django defaults between
  runs. Added reproducible [mutation tests](docs/testing.md) (R22–R24).

- Query plans keep matching keys and explicit database choices on nested
  prefetches, carry field projections across join limits and resolve reverse
  one-to-one accessors with separate query names (A01, A04, A07, A08).
- Nested validation rejects stale related keys. Partial saves distinguish
  numbers from booleans in PostgreSQL JSON arrays. DRF and models agree on
  mixed foreign keys, and JSON output aliases preserve the selected column
  (A03, A06, A13).
- Parent deletion invalidates cached child rows affected by field updates.
  Remote row caching bypasses custom assignment hooks. Shared Redis clients
  initialize once across threads. Early cache handles pick up Django settings
  and tracing waits for configuration (A02, A05, A09, A10).
- The task backend checks worker counts before accepting work and records
  failed attempts as errors. Decorated tasks preserve `self` and `func`
  in keyword payloads (A11, A12).
- Mutation tests now include model saves, task decorators and remote row
  decoding. The README badge uses the same precision as STATUS.md.

- Query plans retain the keys for reverse one-to-one and nested prefetches
  on the selected database, including when a join moves to a separate
  query (B01, B02).
- Write validation checks newly assigned parent keys and rejects stale
  reverse profiles. JSON writes keep the validated field when an extra
  key shares its name (B03, B04, B08).
- Partial updates preserve exact JSON numbers in PostgreSQL arrays and
  support array subclasses. Typed arrays and typed JSON elements retain
  their values across a database round trip (B05–B07).
- Async Redis shutdown supports the legacy asynchronous close method.
  Task attempts preserve their error status with write-only tracing
  adapters (B09, B10).

See the [upgrade checklist](docs/upgrade-0.7.2.md) before deploying.

### Изменения

- Для доступных на запись связей «многие ко многим» с целочисленными
  первичными ключами сгенерированные сериализаторы DRF проверяют входные
  данные и значения, переданные в `save()`. Дробные и пустые ключи
  отклоняются. В PATCH пропустите поле, чтобы сохранить связи, или
  передайте `[]` для очистки, если поле допускает пустой список.
  Для импорта можно явно подключить внутренний адаптер
  `IntegerManyToManyWidget`. Стандартный виджет `django-import-export`
  не изменился.
- После раннего импорта маршрутизатор учитывает настроенные базы. Проверки
  внешних ключей выполняются в базе записи. Автоматический план учитывает
  явный выбор базы, пользовательские запросы предзагрузки, обратные связи,
  связи внутри коллекций, наследование и число столбцов. Для уже заданных
  соединений сохраняется выбор полей (R01, R02, R10, R12–R14, R18).
- Строгая валидация модели и DRF одинаково проверяют вложенные первичные
  ключи и скрывают исходные сообщения об ошибках. При записи скалярных
  значений учитываются явно переданные поля. Частичное сохранение изолирует
  изменяемые значения и допускает перестановку ключей JSON-объекта
  (R03, R06, R08, R09, R11).
- Удалённый кэш ORM обходит модели с обработчиками инициализации.
  Запись через прокси-модель сбрасывает результаты для общей таблицы.
  Сбои записи атрибутов трассировки не прерывают операции кэша. Клиенты Redis
  сохраняют бинарные значения, общий асинхронный пул учитывает интервал
  проверки соединения, при закрытии общего клиента освобождаются соединения
  его пула (R04, R05, R15, R16, R19, R21).
- Декоратор задач передаёт обработчику явно объявленные именованные аргументы.
  Некорректные параметры планирования отклоняются до постановки в очередь.
  Ошибки ожидания и получения имени задачи не останавливают воркер
  (R07, R17, R20).
- Настройка трассировки Django учитывается при вызове. Исправлен пример
  установки двух клиентов кэша. Тесты DRF восстанавливают значения по
  умолчанию. Добавлены воспроизводимые [мутационные тесты](docs/testing.md)
  (R22–R24).

- При предзагрузке вложенных связей план сохраняет ключи сопоставления и
  выбор базы. Ограничение числа соединений учитывает выбор полей. Для
  обратной связи один к одному могут различаться имена доступа и фильтра
  (A01, A04, A07, A08).
- Вложенная проверка отклоняет устаревшую связь. Частичная запись массивов
  JSON в PostgreSQL различает числа и логические значения. DRF и модель
  одинаково проверяют смешанные типы внешних ключей. Внешний псевдоним
  JSON-поля сохраняет привязку к столбцу (A03, A06, A13).
- Удаление родителя сбрасывает кэш дочерних записей, у которых может
  измениться ключ. При нестандартном присваивании полей Nova обходит
  удалённый кэш. Потоки совместно создают один клиент Redis каждого вида.
  Ранние обращения к кэшу учитывают настройки Django после инициализации.
  До неё трассировка выключена (A02, A05, A09, A10).
- Очередь проверяет число воркеров до приёма заданий и отмечает неудачные
  попытки в трассировке. Декоратор сохраняет аргументы `self` и `func`
  при передаче по имени (A11, A12).
- Мутационные тесты охватывают сохранение моделей, декораторы задач и
  чтение удалённого кэша. Точность бейджа README совпадает с STATUS.md.

- При загрузке обратной связи один к одному и вложенных коллекций Nova
  читает ключи сопоставления из выбранной базы, в том числе при замене
  соединения таблиц отдельным запросом (B01, B02).
- Перед записью проверяется ключ, который родитель получил после назначения
  связи. Устаревшая обратная связь отклоняется. Дополнительный ключ с именем
  поля больше не подменяет проверенное значение JSON (B03, B04, B08).
- Частичное сохранение учитывает точность чисел JSON и наследников
  массивов PostgreSQL. Массивы и элементы JSON с обёрткой `TypedField`
  сохраняют значения при записи и чтении (B05–B07).
- Закрытие клиента Redis поддерживает прежний асинхронный метод.
  Ошибка попытки сохраняет статус даже у адаптеров трассировки, которые
  разрешают только запись статуса (B09, B10).

Перед развёртыванием пройдите [проверки для перехода](docs/upgrade-0.7.2.md).

## [0.7.1] - 2026-12-20

### Overview

Django Nova 0.7.1 fixes partial saves, validation on multiple databases,
remote ORM caching and query planning. Before deploying, check your Redis
connection settings and how your clients handle validation errors. See the
[upgrade guide](docs/upgrade-0.7.1.md).

В Django Nova 0.7.1 исправлены частичное сохранение, валидация при работе
с несколькими базами данных, удалённый кэш ORM и планирование запросов.
Перед обновлением проверьте настройки Redis и обработку ошибок валидации
в клиентах. См. [инструкцию по переходу](docs/upgrade-0.7.1.md).

### Fixed

- Reject a partial save when cleaning the proposed row changes a nested JSON value in
  place. [N01]
  Частичное сохранение отклоняется, если при проверке будущей строки метод `clean()` меняет
  вложенные данные JSON на месте.

- Bypass remote ORM snapshots for queries that load models with custom `from_db()` methods,
  including related models. [N02]
  Удалённый кэш пропускает запросы, которые загружают модели с собственным `from_db()`,
  включая связанные модели.

- Invalidate prefetched rows on changes to inherited fields in parent tables. [N03]
  Изменение полей родительской таблицы сбрасывает кэш связанных записей, загруженных через
  `prefetch_related()`.

- Run built-in uniqueness and model constraint checks on the database selected for the
  write. [N04]
  Встроенные проверки уникальности и ограничений модели используют базу данных, выбранную
  для записи.

- Return safe Pydantic error codes in DRF responses, including partial updates. [N05]
  Ответы DRF содержат безопасные коды ошибок Pydantic, в том числе при частичном обновлении.

- Preserve supplied foreign keys across output aliases, exclusions and serializers. [N06]
  Преобразование DTO сохраняет переданные внешние ключи независимо от правил вывода.

- Keep the outcome of a save independent of telemetry failures. [N07]
  Сбой записи атрибутов трассировки не меняет результат сохранения.

- Split wide automatic joins into smaller queries. [N08]
  Слишком широкие автоматические соединения разбиваются на несколько запросов.

- Isolate synchronous wrappers and their coroutines on every attempt. [N09]
  Синхронная обёртка и её корутина выполняются в отдельном контексте каждой попытки.

- Omit raw primary keys and untrusted exception names from diagnostics. [N10]
  Из диагностики исключены значения первичных ключей и произвольные имена исключений.

- Hide Redis client messages from public cache errors and warning logs. [N11]
  Сообщения клиента Redis больше не попадают в публичные ошибки кэша и журналы предупреждений.

- Match legacy PostgreSQL index names to their definitions during migration and rollback. [N12]
  При миграции и откате старые имена индексов сверяются с определениями в каталоге PostgreSQL.

- Retain state operations, routing hints and elidability across migration serialization. [N13]
  Сериализация миграций сохраняет операции состояния, подсказки для роутера и флаг elidable.

- Support foreign key storage names in projected ORM paths. [N14]
  Пути выборки учитывают имена атрибутов внешних ключей.

- Report missing required relationships through the validation API. [N15]
  Отсутствие обязательной связи обрабатывается как ошибка валидации.

- Limit cache tracking metadata and discard expired or superseded keys. [N16]
  Ограничен размер служебного индекса кэша, устаревшие ключи исключаются из учёта.

- Use configured Django cache backend, TTL and capacity when creating the default query cache.
  [N17]
  Кэш запросов по умолчанию учитывает настройки хранилища, срока действия и размера.

- Continue processing the queue if a logging handler raises an exception. [N18]
  Ошибка обработчика журнала больше не останавливает очередь задач.

- Keep nested JSON data out of relationship loading plans. [N19]
  Планировщик отличает вложенные данные JSON от связей моделей.

- Apply input aliases to nested model data and partial updates. [N20]
  Вложенные схемы и частичные обновления учитывают входные псевдонимы.

- Apply the supplied Redis URL when constructing synchronous and asynchronous clients. [N31]
  При создании синхронных и асинхронных клиентов Redis используется явно заданный URL.

- Preserve an existing unqualified select_related() request. [N21]
  Сохраняется ранее заданная загрузка связей через select_related() без аргументов.

- Prefetch optional collections for both synchronous and asynchronous reads. [N22]
  Автоматическая загрузка необязательных коллекций работает в синхронных и асинхронных запросах.

- Release completed task payloads and results from idle workers. [N23]
  Простаивающие воркеры освобождают данные и результаты завершённых задач.

- Validate generated schema defaults, including durations and integer strings. [N24]
  Автосхемы проверяют значения по умолчанию, включая длительности и целые числа в строках.

- Allow an unbound TypedField to have no name in its deconstruction type. [N25]
  Аннотация deconstruct учитывает отсутствие имени у непривязанного TypedField.

- Restore shared references within a prefetched result read from a remote cache. [N26]
  Связанные объекты сохраняют общие ссылки внутри результата, загруженного из удалённого кэша.

- Create the articles application before registering it in the quick start. [N27]
  В инструкции быстрого старта приложение articles создаётся до регистрации.

- Separate the DRF model and serializer modules in the invoice example. [N28]
  В примере DRF модель и сериализатор размещены в отдельных модулях.

- Document the separate pymemcache installation required by the Memcached example. [N29]
  В пример Memcached добавлена установка клиента pymemcache.

- Check every collected service case and the published coverage snapshot in CI. [N30]
  CI сверяет каждый собранный тест с результатами сервисного прогона и проверяет отчёт о
  покрытии.

## [0.7.0] - 2026-12-20

### Overview

Django Nova 0.7.0 changes remote cache serialization, task limits and error
reporting. It also strengthens validation on partial saves and in generated
schemas. Review the [upgrade guide](docs/upgrade-0.7.md) before deploying.

В версии 0.7.0 изменились формат удалённого кэша, лимиты задач и обработка
ошибок. Обновлены проверки при частичном сохранении и в автосхемах.
Перед обновлением см. [инструкцию по переходу](docs/upgrade-0.7.md).

### Changed

- Generated schemas validate durations as `timedelta` and wrapped integer fields
  as `int`. Review the [0.7.0 migration steps](docs/validation.md#migrating-duration-and-integer-fields-to-070)
  before upgrading. [F1]
  Автосхемы проверяют длительности как `timedelta`, а целочисленные поля
  в `TypedField` как `int`. См. [инструкцию по переходу](docs/validation.md).

### Fixed

- Validate partial saves against the current row in a write-side transaction while retaining
  full-instance validation. [V1]
- Retain database checks for wrapped scalar fields during create, alter and reverse
  migrations. Existing tables need a separate constraint review. [V2]
- Accept relation and migration calls from Django’s ConnectionRouter, including historical
  model hints. [D1]
- Route writes for replica-bound instances to NOVA_PRIMARY_DB_ALIAS (default "default") while
  respecting explicit aliases and earlier routers. [D2]
- Propagate db_manager() database selection and hints to async querysets for reads and writes.
  [D3]
- Bypass ambiguous annotated QuerySets and use v5 result keys to prevent type collisions. [K1]
- Use `nova:cache` for Redis and rotate the Memcached namespace by default. Server-wide
  clearing requires both `namespace=None` and `clear(allow_global_clear=True)`. [K2]
  По умолчанию Memcached меняет токен пространства имён. Для очистки всего сервера
  нужны оба явных параметра. [Инструкция по переходу](docs/caching.md)
- Invalidate concrete parent caches after child saves commit, including partial writes. [K3]
- Restart the in-process task backend after shutdown, preserving results and rejecting new
  work while accepted tasks drain. [T1]
- Mark cancelled tasks as CANCELLED, account for interrupted delays and let workers continue
  serving the queue. [T2]
- Treat task span writes as best-effort so an instrumentation failure cannot retry a
  successful handler or hide its task ID. [T3]
- Omit Redis URLs and exception payloads from client initialization and shutdown logs. [S1]
- Use versioned, data-only JSON for Redis and Memcached. Rebuild flat ORM rows using
  the local query schema. Pickle requires explicit opt-in on a trusted store. [S3]
  Redis и Memcached перешли на версионированный JSON. ORM восстанавливает данные
  по локальной схеме. Старые записи нужно [заполнить заново](docs/caching.md).
- Update the development lock to Django 5.2.20 and sqlparse 0.6.1 for security fixes. [S4]
- Refresh affected extras and development dependencies, and pin uv 0.13.12 in CI.
  Review [DRF 3.18 batch error handling](docs/drf.md#batch-error-format). [S4]
  Обновлены зависимости интеграций и разработки. В CI закреплён uv 0.13.12.
  Для DRF 3.18 проверьте [формат ошибок пакетной записи](docs/drf.md#batch-error-format).
- Accept explicit historical model names and a positive batch size in chunked_migration(),
  serialize the callback, and use the schema editor database for reads and transactions. [D6]
- Propagate database and async access failures through the Pydantic bridge. [V3]
- Keep generated UUID defaults for persistence, preserve excluded inputs during PATCH and
  respect string validation aliases. [V4]
- Round-trip scalar foreign keys, including nullable and to_field references, without fetching
  related objects. [V5]
- Accept JSON primitives in generated schemas and honor the JSON field's nullability. [F2]
- Plan nested joins independently when sibling foreign keys reuse a schema, preventing lazy
  SQL during serialization. [Q1]
- Respect explicit only() columns and retain required foreign keys for existing and planned
  joins in both auto() and aauto(). [Q2]
- Preserve joined parent paths when prefetching nested reverse and many-to-many collections.
  [Q4]
- Isolate replica selection by context, honor nested scopes and writes, and fall back to the
  primary when replication lag is unknown. [D4]
- Populate PostgreSQL connection parameters and flat NOVA_* keys while retaining the legacy
  URL and nested mapping. [D5]
- Read the cache backend and TTL from the legacy `NOVA` mapping when their respective
  flat settings are absent. [D5]
  Если соответствующий ключ `NOVA_*` не задан, тип кэша и TTL берутся из
  [словаря NOVA](docs/installation.md#environment-settings-helper).
- Remove reverse-index entries on memory eviction and expiration while preserving failed-
  delete retries. [K4]
- Apply each QuerySetCache instance’s TTL on fill, including when sharing the default memory
  backend. [K5]
- Isolate task contexts and limit each asyncio backend to 1,000 outstanding tasks
  and 1,000 completed results retained for up to one hour by default. [T4]
  Для каждого экземпляра действуют [лимиты](docs/tasks.md) в 1 000 незавершённых
  задач и 1 000 результатов. Срок хранения результата составляет один час.
- Sanitize telemetry and task logs, expose only error categories in task status and
  detach raw Django and Pydantic errors from public validation exceptions. [S2]
  В статусе задачи осталась категория ошибки. Для ошибок Django и Pydantic используйте
  [поля и коды](docs/validation.md) вместо исходного исключения.
- Use Django’s schema editor for AddFieldConcurrently, preserve field options, and quote
  PostgreSQL index identifiers in both migration directions. [M1]
- Check every Nova module with Pyright, including TypedField and the asyncio worker. [C1]
- Check Python 3.13, lower bounds and formatting in CI and fail the full service run on
  skipped tests. [C2]
- Publish the checked documentation artifact in a separate job with write access only on
  pushes to main. [C3]
- Test release commits, pin actions and uv, and verify tags, distribution metadata and Twine
  checks before publishing. [C4]
- Align the security policy with Beta status and distinguish Django 5.2 LTS support from
  compatibility with 5.0 and 5.1. [C5]
- Ship the MIT license and copyright notice in both distribution formats. [C6]
- Report paired unsaved Django and Nova constructor timings as JSON, with separate validation
  and conversion results and checks outside the timer. [P1]
- Identify the archived SQLite cache measurements by their original source hash and document
  how to compare pinned revisions. [P2]
- Check exact asyncio delay requests and wait for task completion with explicit timeouts in
  integration tests. [P3]
- Use locked tools in local hooks and stop tracking four generated diagnostics at the
  repository root. [C8]
- Refresh the service coverage snapshot, archive the XML by commit and stop overwriting
  coverage files in the SQLite documentation build. [C7]

## [0.6.6] - 2026-12-08

### Overview

Extend the repository's fictional invoice contracts with changed-default PATCH
replay, cross-adapter validation, and transactional persistence safety. The
application examples and tests stay in the source repository; they are not a
new Nova runtime API or part of the installed wheel. Runtime behavior and
dependency versions are unchanged from 0.6.5; development status remains **Beta**.
Approval snapshots, rejection auditing, and independent pilots remain planned.

### Persistence safety

- Add 34 contract cases using real transaction boundaries: rollback after SQL
  writes and database errors, nested transaction rollback, first/middle/last
  batch failures, and commit-only callback observations.
- Add a test-only atomic invoice service and unique batch receipt. Commit
  business rows and receipt together; return original IDs on identical replay
  without new writes/default calls, and reject a reused ID with changed content,
  field presence, ordering, or provenance.
- Coordinate PostgreSQL writers using separate connections and observed
  `pg_blocking_pids()` waits. Lock rows before fresh-state validation; verify
  disjoint updates, rejected waiters, rollback handoff, concurrent batch retries,
  and overlapping batches with reversed input order.
- Document the application-owned lock policy, single-database scope, Python
  state after rollback, and the limits of `on_commit`. No automatic locking is
  added to Nova's generated DRF adapter, and a batch fingerprint is not approval.

### Cross-adapter invoice validation contracts

- Add 30 shared fictional invoice scenarios, each executed through structured
  document import, a typed application service, and a real DRF HTTP entry point.
  Reuse the existing invoice model/schema and compare domain decisions, error
  categories/paths, normalized stored values, and original supplied-field sets.
- Define a test-only normalization policy, preserve document provenance and
  omission/null/blank distinctions, and exercise complete merged validation,
  rejected single-row writes, legacy-state repair, and changed-default replay.
  Document parsing delegates to the service; DRF uses Nova's real generated
  serializer. No new public adapter or financial-processing API is introduced.
- Add 60 cases; verify 106 PATCH-contract cases and 350 overlapping combined
  targeted cases on SQLite. Record the author's PostgreSQL acceptance run:
  106 passed in 3.75s with no skips. Persistence safety is covered separately
  in this release; approval snapshots and rejection auditing remain planned.

### Repeated PATCH after a creation-default change

- Extend the existing invoice contract with 13 regression cases. Commit an
  invoice created through DRF with a counted USD default, replace both Django
  and compiled Pydantic defaults with a separate EUR factory, then repeat the
  same PATCH twice. Compare the complete stored row and real merged validation
  inputs after each request; neither update may evaluate the new default.
- Add a subsequent control POST proving the EUR factory is active and runs once.
  Repeat omission/null, field, cross-field, and model-clean rejection controls
  after the switch. Restore default bindings and Django's cached callable even
  after exceptions. Runtime behavior and dependency versions are unchanged.
- Verify the focused contract on SQLite (46 passed) and record the author's
  PostgreSQL run (46 passed in 1.63s, no skips). This closes the sequential
  changed-default/repeated-PATCH acceptance gate. It does not establish batch
  atomicity, concurrency safety, approval, or exactly-once external effects.

## [0.6.5] - 2026-12-07

### Overview

Add regression coverage for PATCH field presence and document first-party
adoption and the next validation workstream. Runtime behavior and dependency
versions are unchanged from 0.6.4. Development status remains **Beta**.

The regression fixtures and tests are available in the source repository;
the PyPI distributions contain the Nova library, not the test harness.

### Adoption and batch-validation roadmap

- Document first-party use in `ai-agents-platform`, including its pinned Nova
  revision, `NovaModel`/Pydantic integration, and application-owned DRF adapters.
- Add a separate Batch Validation & Approval Contract workstream with staged
  acceptance criteria for repeated PATCH, document import, domain services,
  rejection/rollback safety, atomic batches, concurrency, approval, and audit
  examples. Record the green CI baseline for the merged PATCH contracts.
- Keep independent pilots and a possible public testing API conditional on
  external evidence. The roadmap records planned work, not new runtime APIs.

### PATCH presence contracts

- Add a shared invoice domain fixture and regressions distinguishing omitted
  fields from explicit `null`. Cover sparse serializer inputs and real JSON
  PATCH requests through both public DRF adapter imports, with an EUR callable
  default and an existing USD invoice. Verify full merged-state validation,
  preservation of omitted values, no repeated default evaluation, and unchanged
  database rows on transport, schema, cross-field, and save-time rejection.
  These tests preserve the existing runtime behavior.

### Planned work outside this release

- The changed-default/two-identical-PATCH regression, document-import and domain
  service adapters, explicit rollback and batch/concurrency contracts, approval
  workflow, rejection-audit example, and independent pilots remain planned.
  This release does not provide a batch-validation or approval API.

## [0.6.4] - 2026-10-29

### Overview

Record reproducible serializer/GC diagnostics, failure-path tests, and their
documented results. Production serialization, cache behavior, and GC policy
are unchanged from 0.6.3. Development status remains **Beta**.

The diagnostic workers and reports belong to the source repository. Run these
experiments from a repository checkout; the installed wheel contains the Nova
library, not the benchmark/test harness.

### Documentation build

- Pin a compatible PyMdown Extensions version for the existing mkdocstrings
  version after reproducing the incompatible Highlight constructor. Use the
  checked documentation requirements and strict mode in the docs workflow,
  keeping its dependencies separate from the benchmark/test environment.

### Preparatory collection and automatic GC

- Document the completed 32-worker preparation comparison, including GC
  checkpoints, young-generation event counts between full collections and
  collected/uncollectable outcomes. Separate observed scheduling differences
  from the still-unresolved internal trigger mechanism; make no production GC
  or serializer policy change.
- Add paired no/one preparatory full-collection workers for both pytest
  profiles, preserving the previous warmup/read-loop bodies, fixed control
  payload and normal automatic GC. Keep preparation outside read timing;
  compare automatic gen-2 counts, event positions, total GC time and complete
  read lifecycles in 32 fresh processes. Preserve earlier experiments,
  production code and locked dependencies.

### Explicit full-GC probes

- Isolate unit fault-injection tests from threads retained by the parent test
  process, retaining real single-thread checks in diagnostic workers and
  dedicated rejection coverage. This permits the diagnostics to run as part of
  the full suite as well as independently.
- Add a separate diagnostic worker measuring one `gc.collect(2)` after an
  untimed preparatory full collection, using the fixed control payload and
  adjacent autoload/explicit-Django pytest processes. Preserve GC checkpoints
  and return values, restore automatic GC after the explicit pair, and report
  empty and nonempty measurements separately. Keep production code and the
  previous latency experiments unchanged.

### Pytest plugin profiles

- Add paired autoload/explicit-Django pytest diagnostics with verified active
  registrations, unchanged payloads and the existing serializer timing loop.
  Keep timing and startup/warmup inventories in separate fresh processes;
  compare empty gen-2 pauses, full GC scopes and type/module count deltas.
  Preserve production code, previous experiments and locked dependencies.

### GC object inventories

- Add terminal startup/warmup inventories in adjacent fresh minimal-Django and
  pytest workers using the preceding experiment's fixed payloads and environment.
  Report generation/type counts and declared function/class modules, including
  explicit observer/frozen exclusions and cross-process count deltas. Suspend
  automatic GC only during terminal inspection and restore it afterward; keep
  production code and the existing latency experiment unchanged.

### Serializer process environment

- Add a paired minimal-Django/pytest serializer experiment with identical fixed
  payload bytes, shared timing and disposal boundaries, unchanged GC policy and
  adjacent fresh processes in alternating order. Compare empty generation-2
  collections separately; retain full per-scope counts, input/source/version
  checks and incomplete-run evidence. Production cache code is unchanged.

### Instance-hint GC experiment

- Add an opt-in `loads()` comparison for original prefetch payloads versus an
  independent experimental graph with only cached tag QuerySets' instance hints
  removed. Check all concrete model fields, loaded tag membership, independent
  ownership, an unchanged original payload and SQL-free round trips.
- Compare both hint variants in fresh timing/lifetime workers with unchanged GC
  policy. Record disposal boundaries as well as call latency, verify matched
  variant pairs offline, and test cycles, release and rejection of invalid
  controls. This experiment does not remove routing hints in production.

### Verification checkpoint

- The author's full PostgreSQL + Redis + Memcached run on 2026-10-28 passed
  all 2336 tests without skips. Combined line-and-branch coverage was 88%;
  line coverage was 90.4% (3551/3926 executable lines).
- Pyright, Ruff, formatting, generated status/badge checks, strict MkDocs,
  and Git whitespace checks passed. GitHub's Run Tests and Docs & Status
  workflows also passed for the merged diagnostic checkpoint.
- Performance observations come from separate diagnostic workers, not the
  coverage-instrumented verification run. The internal mechanism behind the
  observed full-GC scheduling difference remains an open research question.

## [0.6.3] - 2026-09-21

### Overview

Django Nova is a production-oriented Django infrastructure toolkit for typed
models, schema-driven validation, query planning, caching, and observability.
Development status remains **Beta**. This release strengthens tested runtime
contracts without declaring the whole public API production-stable.

### Cache correctness and isolation

- Coordinate QuerySet cache invalidation across processes through shared Redis
  and Memcached generations scoped by model and database alias. Rotate after a
  successful commit, including when the writer has never populated a query.
- Keep overlapping fills associated with their captured generation so that late
  writes cannot publish old results into a newer generation.
- Add regressions for metadata eviction, backend failures, and replayed metadata
  commands. Known generation transports avoid retrying a metadata write after
  it may already have been applied.
- Track supported related-model dependencies and test their invalidation across
  processes, alongside query-key and transactional read-consistency boundaries.
- Isolate returned lists, models, JSON values, and loaded relations. Retain
  conservative snapshotting for memory and unknown backend implementations.
- Batch generation reads. Avoid redundant snapshots only when a backend exposes
  the appropriate explicit guarantee: detached reads and independent storage on
  writes are separate contracts. Preserve ORM results on the supported cache
  failure paths.

### Backend contracts and diagnostics

- Expand synchronous/asynchronous Redis contracts, Memcached contracts, and real
  backend integration tests, including TTL boundaries, expiry, namespace
  isolation, connection behavior, and failures.
- Add cost and mixed-workload benchmarks, GC diagnostics, and object-lifetime
  checks. Performance results describe their measured workload and environment;
  the next diagnostic stage isolates instrumentation overhead.

### Context and DRF

- Restore nested context scopes with ContextVar tokens and verify async task
  isolation, inheritance, exceptions, cancellation, and logging failure behavior.
- Validate projected scalar Django defaults once on serializer creation and keep
  omitted update fields unchanged.
- Validate foreign keys against their referenced scalar values, including
  to_field, while preserving nested schema handling and persistence objects.
- Validate uploads by name while retaining file contents for storage; respect
  DRF's configured non-field error key.
- Expand serializer, ORM, and viewset contracts for create, full/partial updates,
  defaults, field rules, relationships, files, and save-time validation. Include
  the DRF module in both Pyright configurations.

### Documentation and compatibility

- Complete the executable dogfooding demo, API navigation, and guides for
  validation, caching, tasks, tracing, context, and DRF boundaries.
- Keep Development Status :: 4 - Beta. API stability and deployment suitability
  remain separate from test counts and coverage.
- On TTL-capable backends, non-positive TTL expires/removes the value; use
  ttl=None for persistent storage. Backends that explicitly do not support TTL
  retain their documented behavior.
- Shared generations do not create an atomic transaction between PostgreSQL and
  the cache. Custom transports and storage implementations must meet the stated
  generation and isolation contracts; arbitrary direct/bulk SQL writes do not
  automatically gain signal-based invalidation.
- Nested/M2M serializer writes, relationship defaults, save-time HTTP error
  translation, and batch save atomicity still require explicit application
  handling. GraphQL runtime expansion awaits confirmation of API stability.

### Verified development checkpoint

- Full local PostgreSQL + Redis + Memcached run: **2072 passed, no skips**.
- Combined line-and-branch coverage: **88%**; line coverage approximately **90.45%**.
- Context: **100%** combined coverage; DRF adapter: **94%** combined coverage.
- Python 3.12.13; Pyright: **0 errors, 0 warnings**; Ruff lint and formatting pass.
- Strict documentation build succeeds. These figures describe the supplied
  pre-release checkpoint; refresh generated reports after release preparation.

Full changes: https://github.com/Artem7898/django-nova/compare/v0.6.2...v0.6.3

### DRF adapter runtime contracts

- Validate projected scalar Django defaults on creation and reuse the same
  evaluated values during save. Keep omitted update fields unchanged.
- Adapt foreign-key instances to their referenced values for scalar Pydantic
  fields, including `to_field` references. Preserve nested/optional nested schema
  validation and the original Django objects used for persistence.
- Validate uploaded files by name while retaining the uploaded file for storage.
- Honor DRF's configured `NON_FIELD_ERRORS_KEY` when translating Pydantic errors
  and report invalid schema configuration with a clear `ValueError`.
- Add serializer/ORM regressions for create, full/partial update, defaults,
  required/read-only/nullable/JSON fields, uniqueness, cross-field rules,
  invalid-state repair, save-time validation, list validation, relationships,
  and file contents. Verify generated serializers through viewset POST/PATCH.
- Include the DRF adapter in both Pyright configurations after checking its
  dynamic Django/DRF metadata boundaries.
- Document supported behavior and explicit boundaries for nested/M2M writes,
  normalization, relationship defaults, save-time errors, and batch atomicity.
- Raise measured DRF line-and-branch coverage from 63% to 94% in the focused
  SQLite run; the subsequent full PostgreSQL/Redis/Memcached run also passed.

### Context semantics

- Add behavioral tests for nested and empty context scopes, shallow binding
  snapshots, exceptions, async sibling isolation, task inheritance, cancellation
  and subsequent recovery, and explicit thread propagation boundaries.
- Restore `new_context()` using the original `ContextVar` token. Preserve
  replacement semantics, sync and async body behavior, and the existing
  best-effort structlog bridge.
- Verify that missing structlog and ordinary logging failures preserve Nova
  context behavior and business exceptions, including cancellation.
- Document mutable-value sharing, the synchronous decorator limitation, direct
  structlog binding ownership, and explicit propagation across queue/process
  boundaries. These are boundaries of the existing API, not new propagation
  guarantees.
- Measure 100% combined line-and-branch coverage for `nova.core.context` in the
  focused suite, exceeding the stage's 85% target; full service integration
  subsequently passed.

### Documentation and dogfooding demo

- Add `python -m examples.dogfooding`: an isolated Django app with a committed
  migration, in-memory SQLite and file storage, and executable checks for schema
  selection, unsaved M2M safety, generated timestamps, file names, Decimal
  normalization, validation strictness, public exports, and task submission.
- Add subprocess regressions for the documented command and migration/model
  consistency. Include the executable model source directly in the demo guide.
- Complete installation, architecture, validation, caching, task, tracing,
  migration, and verification guides; repair navigation and local links.
- Correct Python/Django requirements and distinguish local SQLite runs from
  PostgreSQL/Redis/Memcached integration, skipped tests from uncovered code, and
  line coverage from combined line-and-branch coverage.
- Pin the documentation tools separately and build the documentation in strict
  mode in the documentation workflow.
- Correct the database router configuration example and migration helper
  descriptions. SQL generation and routing behavior are unchanged.
- Track remaining serialization/GC diagnostics and conditional GraphQL work
  separately from the completed documentation, Context, and DRF stages.

## [0.6.2]

### Fixed

- Defer signal-driven cache invalidation until the corresponding database
  transaction commits. Rollbacks discard pending invalidation callbacks.
- Prevent an overlapping QuerySet cache fill from republishing stale results
  after invalidation or cache clearing within the same shared process-local state.
- Escape literal Redis key prefixes during synchronous and asynchronous cache
  clearing, preventing glob characters from matching neighboring namespaces.
- Preserve TypedField ORM and migration behavior, verified through database
  write/read round trips and migration application and reversal.

### Added

- Transactional cache invalidation tests covering commit, rollback, savepoints,
  database aliases, repeated signal registration, and backend failures.
- PostgreSQL concurrency regressions for cache fills completing before and
  after a committed write.
- Synchronous Redis backend contracts and asynchronous regression tests for
  expiration, bulk operations, error propagation, and task cancellation.
- Real Redis integration tests for serialization, TTL, persistent overwrites,
  namespace isolation, and clearing large sets of keys.
- SQLite and PostgreSQL integration coverage for TypedField ORM operations
  and migrations.
- Disposable PostgreSQL and Redis services for local integration testing.

### Changed

- Configure CI to run the full suite with PostgreSQL and Redis.
- Include Pyright and Ruff checks in the test workflow.

### Compatibility and scope

- Transactional invalidation occurs after commit rather than immediately
  during model save or deletion.
- The QuerySet cache generation guard coordinates instances sharing the same
  process-local state; it does not provide distributed cache coherence.
- Redis size metrics retain their existing behavior.

### Verification

- Full local PostgreSQL and Redis run: 951 tests passed, with no skips.
- Pyright: 0 errors and 0 warnings under the repository configuration.
- Ruff and git diff --check passed.
- Coverage percentages are reported separately from measured coverage data.
[0.6.2]: https://github.com/Artem7898/django-nova/compare/v0.6.1...v0.6.2


## [0.6.1]

Historical dogfooding and validation improvements included in v0.6.1.
Verification figures below describe the development checkpoint for that release.

Repository dogfooding, validation contracts, and runtime reliability improvements.
These changes describe the reviewed development work; they do not assign a new
release version or imply that the changes are already available on PyPI.

### Fixed

- Completed field-type mapping for the tested scalar fields, including Decimal
  and UUID; use MRO lookup for inherited fields and `Any` for unknown field types.
- Prevented callable Django defaults from being evaluated during Pydantic schema
  generation. Factories now run for each Pydantic instance when the value is omitted.
- Transferred Decimal `max_digits` and `decimal_places` to generated schemas,
  including zero decimal places. Restricted length constraints to supported text
  fields so UUID values do not receive a `max_length` validator.
- Made canonical model serialization respect the selected schema before reading
  attributes. File fields serialize as names/paths; unrelated M2M fields are not
  accessed on unsaved instances.
- Added nested foreign-key serialization for the tested async save scenario,
  replacing raw IDs with schema-selected related data where a nested schema is
  required. Recursive serialization has a depth limit.
- Fixed a runtime `NameError` in `pydantic_to_model()` caused by evaluating a
  type imported only under `TYPE_CHECKING` inside `cast()`.
- Restored `NovaManager` on `NovaModel` and `.auto()` on its querysets. Simplified
  queryset construction and kept database routing hints at a typed boundary.
- Preserved Django field conversion results on model attributes before
  `Model.clean()`, uniqueness checks, and constraint checks.
- Included automatic primary keys in concrete-field metadata while allowing an
  absent database-assigned primary key during validation of a new instance.
- Restored lazy public exports for `get_default_cache`, `NovaManager`,
  `TypedField`, and `TypedQuerySet` at the documented package entry points.
- Fixed all four tracing decorators to keep spans open across awaited coroutine
  execution and record exceptions raised after `await`.
- Isolated ordinary exceptions from internal telemetry setup, recording, status
  updates, and teardown. Preserve business results, original exceptions, and
  cancellation; ignore provider requests to suppress business exceptions.
- Fixed `TypedField` initialization and scalar conversion/validation delegation.
  Preserve constructor overrides without mutating the supplied inner field.
- Made `TypedField` migration descriptions reconstructible and clones independent;
  delegated database value preparation to the inner field.
- Corrected README badge updates to consume the replacement text and reject a
  missing or duplicated coverage badge.

### Added

- Regression contracts for schema whitelisting, file serialization, unsaved M2M
  safety, generated fields, callable defaults, and scalar field constraints.
- Tests proving that `strict_validation=False` skips Pydantic while retaining
  Django field validation and the subsequent model validation stages.
- Subprocess checks that importing public packages does not eagerly load Django
  or Pydantic, alongside public-export identity checks.
- Async tracing tests for span lifetime, exception recording, callable metadata,
  cancellation, and operation without OpenTelemetry.
- Telemetry failure-injection tests covering synchronous and asynchronous calls.
- Tests for `TypedField` scalar conversion, specialized validators, option
  overrides, cloning, migration-code serialization/reconstruction, and DB preparation.
- Moved 20 Django typing-boundary tests out of `tests/typing/__init__.py` into
  `tests/typing/test_django_boundary.py` so normal pytest collection includes them.

### Changed

- Reworked the status generator to distinguish missing measurements (`N/A`) from
  measured zero coverage. Overall line coverage uses XML root counters, while
  the source table includes package initializers and private modules.
- Removed coverage-derived production-readiness labels and hard-coded claims that
  modules have no tests. The generated report states its measurement scope and
  freshness limitations; malformed or missing XML fails generation.
- Reorganized the README around explicit Django/Pydantic responsibilities, working
  example structure, installation bounds, async behavior, and reproducible checks.
- Replaced unsupported zero-overhead and blanket lock-free migration claims with
  scoped descriptions and verification requirements.
- Updated the roadmap to separate verified behavior from outstanding work and
  refer to generated coverage measurements instead of hard-coded percentages.

### Compatibility and remaining scope

- `strict_validation=False` disables only the Pydantic stage; it does not disable
  Django validation or database constraints.
- Field validation now writes converted values back to the instance before
  `Model.clean()`. Code inspecting raw input at that stage must account for this.
- Nested foreign-key serialization can issue synchronous queries for unloaded
  relations. Nested M2M and reverse-relation support remain separate work.
- Telemetry protection covers Nova's internal calls, not application code calling
  span methods directly. Provider signals derived directly from `BaseException`
  are not suppressed.
- `TypedField` verification covers scalar behavior and reconstruction of migration
  code. Real ORM write/read round trips and migration application/rollback remain
  to be tested; relation, file-descriptor, and automatic timestamp integration are
  outside the verified wrapper contract.
- Test success and line coverage are not blanket claims of production readiness
  or unrestricted strict typing across every module.

### Verification

Latest full local run reported for this work:

- **802 tests passed** in **11.80 seconds**.
- **Pyright:** 0 errors, 0 warnings, 0 informations using the repository configuration.
- **Ruff:** all checks passed.
- The focused `TypedField` suite passed **23 tests**, including the existing tests.

Coverage generation and status `--write`/`--check` previously succeeded at the
786-test checkpoint. No coverage percentage is inferred from the later 802-test
run; refresh `coverage.xml` and `STATUS.md` after applying subsequent changes.

---

## [0.6.0] - 2026-09-05 - Type Safety Milestone

### Added
- **nova.typing.django** module (226 lines, 69% coverage)
- `safe_get_attname()` — safe access to .attname with GFK protection
- `get_model_pk()` — typed access to primary key
- `is_generic_foreign_key()` — type guard for virtual fields
- All imports are LAZY (no Django settings when importing)

### Fixed
- **nova.validation.unified** (162 lines, 97% coverage)
- GenericForeignKey guards in _validate_django_fields()
- Safe access to field.clean() and field.attname

- **nova.query.planner** (236 lines, 95% coverage)
- Replaced cast(DjangoField[...]) with getattr()
- Fixed TypeError: Field is not subscriptable

- **nova.core.tracing** (208 lines, 58% coverage)
- Fixed get_tracer(name) parameter
- Fixed issues with OTEL optional dependencies

- **nova.typing.models** (88 lines, 90% coverage)
- Used get_model_pk() for PK access
- Type-safe save() and __repr__()

### Metrics
- **Pyright**: 0 errors, 0 warnings (strict mode) ✅
- **Tests**: 408 passed (+205 from previous run!)
- **Coverage**: 66% (was ~56%) ⬆️
- **Modules**: 58 total (no change)

### Breaking Changes
None - fully backward compatible.

---

## [0.5.1] — 2026-06-27

### 🐛 Fixed

- **Critical:** Fixed `SchemaRegistry` caching logic. Previously, schemas were cached by metaclass (`type[model_cls]`), meaning the cache never hit. Now correctly cached by the model class itself.
- **Critical:** Fixed `to_dict()` and validation pipeline crash (`AttributeError`) when models with `ForeignKey` were iterated, due to unfiltered `ForeignObjectRel` in `_meta.get_fields()`.
- Fixed `TaskError` import mismatch in `tasks/__init__.py` public facade.
- Fixed `splitter.py` type signature preventing `pks=` kwargs from being passed to chunked migrations.

### 🔧 Changed

- **Type Safety:** Achieved `pyright --strict` **0 errors** across the entire codebase (`src/nova`).
- **Internal:** Canonicalized the "Safe Import" pattern for optional dependencies (OTEL, Redis, FastAPI, DRF, Strawberry) to completely isolate `Unknown` type cascading.
- **Internal:** Isolated OpenTelemetry tracing behind a strict `SpanLike` Protocol at the module boundary.
- Replaced deprecated `asyncio.iscoroutinefunction` with `inspect.iscoroutinefunction`.
- Enforced strict generic typing on internal data structures (`QueryPlan`, `_TaskPayload`, `TTLCache`).

### 🔒 Security

- Isolated optional package imports (e.g., `fastapi`, `strawberry`) to guarantee **zero runtime `ImportError`** for users who only install the core `django-nova` package.

---

## [0.5.0] — 2026-07-20

### 🐛 Fixed

- Corrected `django-modern-rest` description in the comparison table from "ORM toolkit" to "API framework". Thank you to Nikita Sobolev (wemake-services) for the correction.
- Removed Django Vanilla Views from the comparison table (irrelevant to the validation/API domain).

### 📊 Changed

- Added a comprehensive, fact-checked comparison table positioning django-nova against Django Modern REST, Django Ninja, and drf-pydantic.
- Updated benchmarks with real measurements: Pure Pydantic baseline (0.663 µs) vs NovaModel (1.818 µs), absolute overhead +1.155 µs per object.
- Rewrote the Roadmap into two honest sections: ✅ Already Shipped and 🚧 Future Work.
- Rewrote README sections: Problem Statement, Philosophy, Architecture, Installation, Quick Start, Schema Compiler, Smart Query Planner, Distributed Context, Infrastructure, Smart Cache, Zero-Downtime Migrations, Benchmarks.

---

## [0.4.0] — 2026-08-15

### ✨ Added

- Initial stable release.
- Typed ORM, Managers, and QuerySets with full `pyright --strict` compatibility.
- Pydantic Bridge & Unified Validation with bidirectional sync.
- Full Async ORM integration with native `AsyncTypedQuerySet` and `.aauto()` query planner.
- Auto DRF Serializer generation (`to_drf_serializer`).
- Auto Django Admin generation (`compile_admin`).
- Deep Query Planner with automatic field deferral.
- Unified Redis Client, Distributed Locks, Rate Limiter, and Pub/Sub facade.
- Lag-Aware Read Replica Router with automatic Master failover.
- Zero-Downtime Migrations via PostgreSQL `CONCURRENTLY`.
- OpenTelemetry Tracing, Structlog, and Distributed Context (correlation IDs).
- Stable Public API with PEP 562 Facades and Semver compliance.

---

## [0.2.0] - 2026-05-06 - "Enterprise & Ecosystem"

### Added
- **Structured Observability:** Integrated `structlog` for machine-readable JSON logging. Cache miss/hit events now include ISO-timestamps and execution timings.
- **Distributed Tracing:** Added OpenTelemetry integration (`nova.core.tracing`). Automatic spans for `Model.save()` and `QuerySetCache` operations. Uses "Safe Import" pattern (0 overhead if OTEL is not installed).
- **Migration Safety:** Implemented `AddFieldConcurrently` and `CreateIndexConcurrently` for true zero-downtime schema changes on PostgreSQL.
- **DRF Auto-Serializer:** Added `to_drf_serializer()`. Dynamically generates Django Rest Framework `ModelSerializer` that delegates business logic validation strictly to Pydantic schemas.
- **FastAPI Auto-Router:** Added `to_fastapi_router()`. Dynamically generates FastAPI endpoints (`GET/POST`) bound to Django ORM.
- **Native OpenAPI:** FastAPI routers automatically generate perfect Swagger/OpenAPI schemas using runtime signature injection (`inspect.Signature`), bypassing PEP 563 limitations.

[0.5.1]: https://github.com/Artem7898/django-nova/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/Artem7898/django-nova/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Artem7898/django-nova/releases/tag/v0.4.0

[0.6.3]: https://github.com/Artem7898/django-nova/compare/v0.6.2...v0.6.3
[0.6.4]: https://github.com/Artem7898/django-nova/compare/v0.6.3...v0.6.4
[0.7.6]: https://github.com/Artem7898/django-nova/compare/v0.7.5...v0.7.6
[0.7.5]: https://github.com/Artem7898/django-nova/compare/v0.7.4...v0.7.5
[0.7.4]: https://github.com/Artem7898/django-nova/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/Artem7898/django-nova/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/Artem7898/django-nova/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/Artem7898/django-nova/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/Artem7898/django-nova/compare/v0.6.6...v0.7.0
[0.6.6]: https://github.com/Artem7898/django-nova/compare/v0.6.5...v0.6.6
[0.6.5]: https://github.com/Artem7898/django-nova/compare/v0.6.4...v0.6.5
