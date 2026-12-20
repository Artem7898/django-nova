"""Prefetch queries read inherited fields outside the root SQL statement."""

import pytest
from django.apps import apps
from django.db import connection

from nova.cache.dependencies import query_dependencies
from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache
from tests.cache.test_related_invalidation import cache_pair as cache_pair
from tests.cache.test_related_invalidation import change_transaction
from tests.cache.test_related_invalidation import relations as relations
from tests.cache.test_remote_rows import remote_pair as remote_pair


@pytest.fixture
def library(relations):
    models = [
        apps.get_model("nova_cache_relations_tests", name)
        for name in ("Publication", "Edition", "Shelf", "SignedEdition")
    ]
    publication, edition, shelf, _ = models
    with connection.schema_editor() as editor:
        for model in models:
            editor.create_model(model)
    try:
        book = edition.objects.create(title="before", number=1)
        shelf.objects.create(edition=book)
        yield publication.objects.get(pk=book.pk), edition, shelf
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(models):
                editor.delete_model(model)


def test_prefetch_includes_only_ancestors_of_loaded_models(library):
    _, _, shelf = library

    def dependencies(*paths):
        query = shelf.objects.prefetch_related(*paths)
        return {model._meta.model_name for model in query_dependencies(query).models}

    assert dependencies() == {"shelf"}
    assert dependencies("edition") == {"shelf", "edition", "publication"}
    assert dependencies("edition__shelf_set") == {"shelf", "edition", "publication"}
    assert dependencies("signed_editions") == {"shelf", "signededition", "edition", "publication"}


def check_parent_save(library, reader, writer, rollback, django_assert_num_queries):
    publication, edition, shelf = library
    # A writer that only subscribes to the root must still notice Publication.save().
    connect_invalidation(shelf, cache=writer)
    root = shelf.objects.all()
    prefetch = root.prefetch_related("edition")
    joined = root.select_related("edition")
    direct = edition.objects.all()

    def titles():
        return (
            reader.get_or_set(prefetch)[0].edition.title,
            reader.get_or_set(joined)[0].edition.title,
            reader.get_or_set(direct)[0].title,
        )

    reader.get_or_set(root)
    assert titles() == ("before",) * 3
    with django_assert_num_queries(0):
        assert titles() == ("before",) * 3

    key = reader._generate_key(prefetch)[0]
    with change_transaction(rollback):
        publication.title = "after"
        publication.save()
        assert reader.get_or_set(prefetch)[0].edition.title == "after"
        assert reader._generate_key(prefetch)[0] == key
        assert reader._state.backend.get(key) is not None

    expected = "before" if rollback else "after"
    assert prefetch.get().edition.title == expected
    if not rollback:
        assert titles() == (expected,) * 3
    with django_assert_num_queries(0):
        assert titles() == (expected,) * 3
        assert reader.get(root)[0].edition_id == publication.pk


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_parent_save_invalidates_prefetch(library, cache_pair, rollback, django_assert_num_queries):
    check_parent_save(library, *cache_pair, rollback, django_assert_num_queries)


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_remote_parent_save_invalidates_prefetch(
    library, remote_pair, rollback, django_assert_num_queries
):
    backend, make = remote_pair
    reader = QuerySetCache(backend=backend)
    writer = QuerySetCache(backend=make())
    check_parent_save(library, reader, writer, rollback, django_assert_num_queries)
