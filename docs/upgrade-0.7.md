# Django Nova 0.7.0

## Upgrading from 0.6.6

Keep the extras your application already uses and pin the new version in
your dependency manager. For example, a project using Redis and DRF can run
`uv add 'django-nova[redis,drf]==0.7.0'`. Review your own dependency lock
and use a supported Django 5.2 LTS patch release.

### Before deployment

1. **Review generated schemas.** Durations become `timedelta` and wrapped
   integer fields become `int`. Test string inputs such as `"0042"`, which
   becomes `42`. Use an explicit schema if leading zeros must survive.
   See [conversion examples](validation.md#migrating-duration-and-integer-fields-to-070).
2. **Check writes.** Partial saves may validate both the original instance
   and a projected database row. Keep validation hooks free of side effects.
   Inspect existing tables for missing checks on wrapped positive integer
   fields. [Add a corrective migration](migrations.md) if needed.
3. **Review cache settings.** A legacy `NOVA` dictionary can now supply
   `CACHE_BACKEND` and `CACHE_TTL`. Each corresponding
   [flat setting](installation.md#environment-settings-helper) takes precedence.
4. **Update consumers.** Use `NovaValidationError.details` for field codes and
   `TaskResult.error` for the failure category. Stop parsing raw exception
   messages. DRF 3.18 uses [indexed batch errors](drf.md#batch-error-format).

### During rollout

- Use a fresh Redis key prefix or Memcached namespace per application and
  environment. Move readers, writers and invalidators together. Refill from
  the database. [Remote caches](caching.md#remote-cache-migration) use
  data-only JSON and treat old pickle entries as misses. A Memcached clear
  now rotates the namespace by default.
- Each [asyncio backend](tasks.md#queue-and-result-limits) defaults to
  1,000 outstanding tasks, 1,000 retained results and a one-hour result TTL.
  Handle `asyncio.QueueFull` at submission and `None` on lookup after eviction.
- Check the deployed version with `python -c "import nova; print(nova.__version__)"`.
  Exercise a partial save, a cache fill and invalidation, and a task retry.
  If you roll back, isolate the previous cache format under a fresh prefix
  or namespace and rebuild from the database.

## Переход с 0.6.6

Сохраните используемые дополнения и закрепите новую версию в менеджере
зависимостей. Например, для проекта с Redis и DRF выполните
`uv add 'django-nova[redis,drf]==0.7.0'`. Проверьте lock-файл приложения
и используйте поддерживаемую версию Django 5.2 LTS с актуальными исправлениями.

### Перед обновлением

1. **Проверьте автосхемы.** Длительность получает тип `timedelta`, а целое
   число в `TypedField` получает тип `int`. Строка `"0042"` превращается в
   число `42`. Чтобы сохранить ведущие нули, задайте явную схему.
   См. [примеры преобразования](validation.md).
2. **Проверьте запись в БД.** При частичном сохранении валидация может
   выполниться дважды, для экземпляра и для обновляемой строки. Избегайте
   побочных эффектов в валидаторах. Проверьте ограничения на уже созданных
   столбцах с обёрнутыми положительными целыми числами. При необходимости
   [добавьте ограничение отдельной миграцией](migrations.md).
3. **Проверьте настройки кэша.** Словарь `NOVA` теперь может задавать
   `CACHE_BACKEND` и `CACHE_TTL`. У каждой соответствующей
   [настройки верхнего уровня](installation.md#environment-settings-helper)
   есть приоритет.
4. **Обновите обработку ошибок.** Коды ошибок полей доступны в
   `NovaValidationError.details`, категория сбоя задачи в `TaskResult.error`.
   Уберите разбор исходных сообщений исключений. DRF 3.18 возвращает
   [словарь ошибок с индексами](drf.md#batch-error-format) для пакетных запросов.

### Во время развёртывания

- Выделите новый префикс Redis или пространство имён Memcached для каждого
  приложения и окружения. Переведите чтение, запись и инвалидацию одновременно.
  Заполните кэш заново из БД. [Удалённые кэши](caching.md) используют JSON
  и считают старые записи pickle промахами. При очистке Memcached по умолчанию
  меняется токен пространства имён.
- В каждом [бэкенде asyncio](tasks.md) по умолчанию допускается до 1 000
  незавершённых задач. Хранятся до 1 000 результатов в течение часа.
  Обработайте `asyncio.QueueFull` при отправке и `None` при поиске
  уже удалённого результата.
- Проверьте установленную версию командой
  `python -c "import nova; print(nova.__version__)"`. Проверьте частичное
  сохранение, заполнение и инвалидацию кэша, повтор задачи. При откате
  выделите старой версии новый префикс или пространство имён и заполните
  кэш из БД.
