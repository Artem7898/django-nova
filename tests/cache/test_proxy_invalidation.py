"""Proxy writes must invalidate results that read the same concrete table."""

from unittest.mock import call, patch

import pytest
from django.apps import apps

from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache
from tests.cache.test_related_invalidation import cache_pair as cache_pair
from tests.cache.test_related_invalidation import change_transaction
from tests.cache.test_related_invalidation import relations as relations
from tests.cache.test_remote_rows import remote_pair as remote_pair


def check_proxy_write(relations, reader, writer, operation, rollback, django_assert_num_queries):
    proxy = apps.get_model("nova_cache_relations_tests", "NestedProfileProxy")
    target = proxy.objects.get(pk=relations.profile.pk)
    query = relations.Article.objects.prefetch_related("author__profile")
    direct = relations.Author.objects.filter(pk=relations.author.pk)

    def label():
        profile = reader.get_or_set(query)[0].author.profile
        return profile.label if profile else None

    assert reader.get_or_set(direct)[0].profile_id == target.pk
    assert label() == "profile-old"
    with django_assert_num_queries(0):
        assert reader.get_or_set(direct)[0].profile_id == target.pk
        assert label() == "profile-old"
    key = reader._generate_key(query)[0]
    with patch.object(writer, "invalidate_model", wraps=writer.invalidate_model) as invalidate:
        with change_transaction(rollback):
            if operation == "save":
                target.label = "changed"
                target.save(update_fields=["label"])
            else:
                target.delete()
            invalidate.assert_not_called()
            assert reader._generate_key(query)[0] == key
            assert reader._state.backend.get(key) is not None
        if rollback:
            invalidate.assert_not_called()
            with django_assert_num_queries(0):
                assert label() == "profile-old"
                assert reader.get_or_set(direct)[0].profile_id == relations.profile.pk
        else:
            assert reader.get(query) is None
            expected_calls = [call(relations.Profile._meta.label_lower, "default")]
            if operation == "delete":
                # Django clears Author.profile_id without an Author post_save.
                assert reader.get(direct) is None
                assert reader.get_or_set(direct)[0].profile_id is None
                expected_calls.append(call(relations.Author._meta.label_lower, "default"))
            else:
                assert reader.get(direct)[0].profile_id == relations.profile.pk
            assert invalidate.call_args_list == expected_calls
            expected = "changed" if operation == "save" else None
            assert label() == expected
            with django_assert_num_queries(0):
                assert label() == expected


@pytest.mark.parametrize("operation", ["save", "delete"])
@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_proxy_write_invalidates_prefetch(
    relations, cache_pair, operation, rollback, django_assert_num_queries
):
    check_proxy_write(relations, *cache_pair, operation, rollback, django_assert_num_queries)


@pytest.mark.parametrize("operation", ["save", "delete"])
@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_remote_proxy_write_invalidates_prefetch(
    relations, remote_pair, operation, rollback, django_assert_num_queries
):
    backend, make = remote_pair
    reader = QuerySetCache(backend=backend)
    writer = QuerySetCache(backend=make())
    connect_invalidation(relations.Article, cache=writer)
    check_proxy_write(relations, reader, writer, operation, rollback, django_assert_num_queries)


@pytest.mark.parametrize("write_proxy", [False, True])
def test_proxy_and_concrete_rows_share_invalidation_but_keep_their_type(
    relations, remote_pair, write_proxy, django_assert_num_queries
):
    backend, make = remote_pair
    reader = QuerySetCache(backend=backend)
    writer = QuerySetCache(backend=make())
    proxy = apps.get_model("nova_cache_relations_tests", "ProfileProxy")
    connect_invalidation(proxy, cache=writer)
    connect_invalidation(relations.Article, cache=writer)
    models = (relations.Profile, proxy)
    joined = relations.Article.objects.select_related("author__profile")

    def read(expected):
        for model in models:
            row = reader.get_or_set(model.objects.all())[0]
            assert type(row) is model
            assert row.label == expected
        assert reader.get_or_set(joined)[0].author.profile.label == expected

    read("profile-old")
    with django_assert_num_queries(0):
        read("profile-old")
    target = proxy.objects.get() if write_proxy else relations.profile
    target.label = "new"
    with patch.object(writer, "invalidate_model", wraps=writer.invalidate_model) as invalidate:
        target.save(update_fields=["label"])
        invalidate.assert_called_once_with(relations.Profile._meta.label_lower, "default")
    read("new")
    with django_assert_num_queries(0):
        read("new")


def check_explicit_proxy_invalidation(reader, writer, profile, name):
    proxy = apps.get_model("nova_cache_relations_tests", "NestedProfileProxy")
    sibling = apps.get_model("nova_cache_relations_tests", "ProfileProxy")
    queries = [model.objects.all() for model in (profile, sibling, proxy)]
    for query in queries:
        assert reader.get_or_set(query)[0].label == "profile-old"
        assert reader.get(query)[0].label == "profile-old"

    assert proxy.objects.update(label="new") == 1
    writer.invalidate_model(name, db="default")
    for query in queries:
        assert reader.get(query) is None
        row = reader.get_or_set(query)[0]
        assert row.label == "new"
        assert type(row) is query.model


@pytest.mark.parametrize(
    "name", ["NestedProfileProxy", "nova_cache_relations_tests.nestedprofileproxy"]
)
def test_bulk_proxy_invalidation(relations, cache_pair, name):
    check_explicit_proxy_invalidation(*cache_pair, relations.Profile, name)


def test_remote_bulk_proxy_invalidation(relations, remote_pair):
    backend, make = remote_pair
    check_explicit_proxy_invalidation(
        QuerySetCache(backend=backend),
        QuerySetCache(backend=make()),
        relations.Profile,
        "nova_cache_relations_tests.NestedProfileProxy",
    )
