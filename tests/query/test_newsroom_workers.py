"""Shared data and independent query counts on four processes."""

import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import pytest
from django.db import connection

from tests.query.newsroom_worker import measure, start_worker
from tests.query.test_fastapi_router import NewsArticle, NewsAuthor, NewsEditor, seed_newsroom


@pytest.mark.django_db(transaction=True)
def test_four_workers_load_the_same_thirty_articles(tmp_path):
    seed_newsroom()
    assert [model.objects.count() for model in (NewsArticle, NewsAuthor, NewsEditor)] == [30, 30, 1]
    database = connection.settings_dict["NAME"]
    if connection.vendor == "sqlite":
        # An in-memory database cannot be shared across spawned processes.
        import sqlite3
        from contextlib import closing

        database = str(tmp_path / "newsroom.sqlite3")
        with closing(sqlite3.connect(database)) as snapshot:
            connection.connection.backup(snapshot)

    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(
        max_workers=4,
        mp_context=ctx,
        initializer=start_worker,
        initargs=(database, ctx.Barrier(4)),
    ) as pool:
        futures = [pool.submit(measure) for _ in range(4)]
        results = [future.result(timeout=120) for future in futures]

    assert len({pid for pid, _ in results}) == 4
    print("SQL per process (lazy, author, auto, GET):", results)
    assert [counts for _, counts in results] == [[61, 31, 1, 1]] * 4
