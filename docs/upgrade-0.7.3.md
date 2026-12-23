# Upgrading from 0.7.2 / Переход с 0.7.2

These changes are unreleased. Test the write paths and database aliases your application uses on a copy of its data.

Изменения ещё не выпущены. На копии данных проверьте операции записи и маршрутизацию между базами вашего приложения.

## Write database for nested relations (C-N1)

**EN**  When validating nested foreign keys and one-to-one links, `save()` and `asave()` now fetch persisted related values on the write database, including `to_field` joins and partial updates. Deferred keys on an existing row are read from the same database. Save changed parents first. This can add reads even for a cached relation. Standalone `to_pydantic()` still reflects the in-memory draft.

**RU**  При проверке вложенных внешних ключей и связей один к одному `save()` и `asave()` читают сохранённые данные из БД записи. Это касается и `to_field`, и частичного обновления. Отложенные ключи существующей строки загружаются из той же БД. Сначала сохраните изменения родительской записи. Возможны дополнительные запросы даже при загруженной связи. Отдельный вызов `to_pydantic()` по-прежнему отражает состояние черновика в памяти.

## Atomic relation updates (DN72-01)

**EN**  Generated DRF M2M fields resolve request keys and save overrides on the parent's write database. Save the parent and links on a single database, so a rejected relation rolls back both. Refresh in-memory instances after rollback.

**RU**  Автоматические поля M2M в DRF разрешают ключи запроса и аргументов `save()` в базе записи родителя. Храните родителя и связи в одной БД для общего отката. После отката перечитайте объект из БД.
