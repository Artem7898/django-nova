"""Test database setup and async ORM connection cleanup."""

import asyncio
from threading import get_ident

import pytest
from asgiref.sync import sync_to_async
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created


async def _close_async_orm_connections() -> None:
    from django.db import connections

    # Resolve and close connections inside the thread-sensitive ORM worker.
    await sync_to_async(
        connections.close_all,
        thread_sensitive=True,
    )()


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Create unmigrated test tables and clean up the async ORM worker."""
    from django.core.management import call_command

    try:
        with django_db_blocker.unblock():
            call_command(
                "migrate",
                run_syncdb=True,
                verbosity=0,
                interactive=False,
            )

        yield
    finally:
        # This finalizer runs before the underlying django_db_setup finalizer.
        with django_db_blocker.unblock():
            asyncio.run(_close_async_orm_connections())


@pytest.fixture
def asgi_connections(transactional_db):
    # FastAPI runs synchronous endpoints outside Django's request lifecycle.
    main_thread = get_ident()
    workers = []

    def remember(connection, **kwargs):
        if get_ident() != main_thread:
            connection.force_debug_cursor = True
            workers.append(connection)

    connection_created.connect(remember)
    try:
        yield workers
    finally:
        connection_created.disconnect(remember)
        for worker in workers:
            worker.inc_thread_sharing()
            try:
                # Close worker handles even on SQLite. The main connection keeps the DB alive.
                BaseDatabaseWrapper.close(worker)
            finally:
                worker.dec_thread_sharing()
