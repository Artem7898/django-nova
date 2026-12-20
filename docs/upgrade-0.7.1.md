# Django Nova 0.7.1

## Upgrading from 0.7.0

Keep the extras your application uses. For example, a project using Redis and
Django REST Framework can run `uv add 'django-nova[redis,drf]==0.7.1'`.
If you are upgrading from 0.6.6, review the [0.7.0 changes](upgrade-0.7.md)
first.

### Before deployment

1. **Check the cache destination.** The default query cache now uses
   `NOVA_CACHE_BACKEND`, `NOVA_CACHE_TTL` and `NOVA_CACHE_MAXSIZE`. To retain
   the old defaults, use `"memory"`, `300` seconds and `1000` entries.
   Check `NOVA_REDIS_URL` and any deprecated `url=` arguments. An explicit
   client takes priority, followed by an explicit URL, then the shared
   client. Verify the host, port and database on both sync and async paths.
2. **Check your API clients.** [DRF validation](drf.md) returns safe messages
   for schema errors. Use error codes in your serializer and avoid parsing
   validator text. Public Redis errors also omit the underlying client message.
3. **Exercise partial saves and schema defaults.** If `clean()` changes
   nested JSON during a partial save, Nova can reject the write. Make the
   intended changes explicitly before saving and include the affected fields
   in `update_fields`. Generated schemas validate defaults. For foreign keys,
   declare the Django field name and accept older input names through
   `validation_alias`. See [validation](validation.md).
4. **Review PostgreSQL indexes.** For older migrations that used unquoted
   mixed-case names, check for conflicting or duplicate indexes before
   applying or reversing `CreateIndexConcurrently`. Resolve ambiguities
   manually. See [migrations](migrations.md).

### Rollout

Restart readers and writers together. The new [remote ORM snapshot format](caching.md)
uses separate result keys. Expect extra reads during warm-up. Queries loading
models with a custom `from_db()` bypass remote ORM snapshots. For invalidation
across processes, use the native Redis or Memcached backend. Monitor query
counts for wide [automatic relation plans](api/query.md), which can now split
a large join into smaller queries.

## Переход с 0.7.0

Сохраните дополнительные зависимости приложения. Например, для Redis и
Django REST Framework выполните `uv add 'django-nova[redis,drf]==0.7.1'`.
При переходе с 0.6.6 сначала изучите [изменения в 0.7.0](upgrade-0.7.md).

### Перед обновлением

1. **Проверьте хранилище кэша.** Кэш запросов по умолчанию теперь учитывает
   `NOVA_CACHE_BACKEND`, `NOVA_CACHE_TTL` и `NOVA_CACHE_MAXSIZE`. Прежние
   значения по умолчанию — `"memory"`, `300` секунд и `1000` записей.
   Проверьте `NOVA_REDIS_URL` и устаревшие аргументы `url=`. Приоритет имеет
   переданный клиент, затем явный URL и затем общий клиент. Сверьте адрес,
   порт и номер базы для синхронных и асинхронных подключений.
2. **Проверьте клиенты API.** При отклонении данных схемой [DRF](drf.md)
   возвращает безопасные сообщения. В сериализаторе используйте коды ошибок.
   Уберите зависимость от текста валидатора. Публичные ошибки Redis также
   больше не содержат исходных сообщений клиента.
3. **Проверьте частичные записи и значения по умолчанию.** Если `clean()`
   меняет вложенный JSON при частичном сохранении, Nova может отклонить запись.
   Вносите изменения явно до сохранения и перечисляйте затронутые поля в
   `update_fields`. Автосхемы проверяют значения по умолчанию. Для внешних
   ключей используйте имя поля Django, а прежние входные имена принимайте
   через `validation_alias`. См. [валидацию](validation.md).
4. **Проверьте индексы PostgreSQL.** Если старые миграции использовали имена
   в смешанном регистре без кавычек, проверьте наличие конфликтов и дубликатов
   перед выполнением или откатом `CreateIndexConcurrently`. При неоднозначности
   устраните конфликт вручную. См. [миграции](migrations.md).

### Развёртывание

Обновите и перезапустите все процессы чтения и записи одновременно.
[Удалённый кэш ORM](caching.md) использует новые ключи для результатов.
При прогреве ожидайте дополнительных обращений к БД. Запросы, загружающие
модели с собственным `from_db()`, обходят удалённый кэш ORM. Для инвалидации
между процессами используйте встроенный бэкенд Redis или Memcached. Следите
за числом запросов при [автоматической загрузке связей](api/query.md).
Планировщик теперь может разделять большое соединение на несколько запросов.
