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
