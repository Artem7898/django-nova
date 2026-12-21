"""Boundaries for signal subscriptions and plans with incomplete dependencies."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from django.db import connection, connections, models, transaction
from django.db.models.signals import m2m_changed
from django.test.utils import isolate_apps

from nova.cache.backends.memory import MemoryCacheBackend
from nova.cache.dependencies import UncacheableQueryError, query_dependencies, related_model_graph
from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache
from tests.cache.test_related_invalidation import relations as relations
from tests.models import CachedItem


@pytest.mark.parametrize("config", [SimpleNamespace(), SimpleNamespace(cache_enabled=False)])
def test_disabled_subscription_does_not_notify_writer(relations, config, monkeypatch):
    writer = Mock(spec=QuerySetCache)
    monkeypatch.setattr(relations.Article, "_nova_config", config)
    connect_invalidation(relations.Article, cache=writer)
    relations.article.save(update_fields=["title"])
    writer.invalidate_model.assert_not_called()


def test_m2m_notifications_require_post_action(relations):
    writer = Mock(spec=QuerySetCache)
    writer.invalidate_model.return_value = 0
    connect_invalidation(relations.Article, cache=writer)
    through = relations.Article.tags.through

    def send(action):
        m2m_changed.send(
            sender=through,
            instance=relations.article,
            action=action,
            model=relations.Tag,
            reverse=False,
            pk_set=None,
            using="default",
        )

    send("pre_clear")
    writer.invalidate_model.assert_not_called()
    send("post_clear")
    writer.invalidate_model.assert_called_once_with(through._meta.label_lower, "default")


@isolate_apps("tests.cache.relations_app")
def test_hidden_reverse_dependency_still_subscribes_to_writes():
    class Shelf(models.Model):
        class Meta:
            app_label = "nova_cache_relations_tests"

    class Book(models.Model):
        shelf = models.ForeignKey(Shelf, on_delete=models.CASCADE, related_name="+")

        class Meta:
            app_label = "nova_cache_relations_tests"

    subscribed, _ = related_model_graph(Shelf)
    assert set(subscribed) == {Book, Shelf}


@pytest.mark.parametrize("path", ["aaa", "zzz", "title"])
def test_unknown_prefetch_names_cannot_match_nearby_accessors(relations, path):
    with pytest.raises(UncacheableQueryError):
        query_dependencies(relations.Article.objects.prefetch_related(path))


@pytest.mark.parametrize("reason", ["database", "queryset"])
def test_prefetch_rejects_implicit_manager_overrides(relations, monkeypatch, reason):
    class CustomQuerySet(models.QuerySet):
        pass

    manager = relations.Tag._default_manager
    if reason == "database":
        monkeypatch.setattr(manager, "_db", "other")
    else:
        monkeypatch.setattr(manager, "_queryset_class", CustomQuerySet)
    with pytest.raises(UncacheableQueryError):
        query_dependencies(relations.Article.objects.prefetch_related("tags"))


@pytest.mark.parametrize("plan", ["select", "tables", "union", "lock"])
def test_query_plans_requiring_database_execution(plan):
    base = CachedItem.objects.all()
    query = {
        "select": base.extra(select={"computed": "1"}),
        "tables": base.extra(tables=["external_table"]),
        "union": base.union(base),
        "lock": base.select_for_update(),
    }[plan]
    with pytest.raises(UncacheableQueryError):
        query_dependencies(query)


def test_only_plain_json_literals_have_known_annotation_conversion():
    class CustomLiteral(models.Value):
        pass

    class CustomJSONField(models.JSONField):
        pass

    def dependencies(expression):
        return query_dependencies(CachedItem.objects.annotate(metadata=expression))

    payload = {"nested": [1, 2]}
    ordinary = dependencies(models.Value(payload, output_field=models.JSONField()))
    assert ordinary.models == (CachedItem,)
    for expression in (
        CustomLiteral(payload, output_field=models.JSONField()),
        models.Value(1, output_field=models.IntegerField()),
        models.Value(payload, output_field=CustomJSONField()),
        models.Value(payload, output_field=models.JSONField(encoder=json.JSONEncoder)),
        models.Value(payload, output_field=models.JSONField(decoder=json.JSONDecoder)),
    ):
        with pytest.raises(UncacheableQueryError):
            dependencies(expression)


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        pytest.param(models.SET_NULL, [None], id="set-null"),
        pytest.param(models.SET_DEFAULT, [1], id="set-default"),
        pytest.param(models.SET(1), [1], id="set-value"),
        pytest.param(models.CASCADE, [], id="cascade"),
    ],
)
@isolate_apps("tests.cache.relations_app")
def test_delete_updates_hidden_fk_on_signal_database(
    relations, django_db_blocker, policy, expected
):
    class Team(models.Model):
        class Meta:
            app_label = "nova_cache_relations_tests"

    class Member(models.Model):
        team = models.ForeignKey(Team, null=True, default=1, on_delete=policy, related_name="+")
        _nova_config = SimpleNamespace(cache_enabled=True)

        class Meta:
            app_label = "nova_cache_relations_tests"

    with connection.schema_editor() as editor:
        editor.create_model(Team)
        editor.create_model(Member)
    # A second connection to the same test database makes a wrong callback alias observable.
    alias = "nova_delete_secondary"
    secondary = connection.copy(alias=alias)
    connections[alias] = secondary
    try:
        with django_db_blocker.unblock():
            Team.objects.using(alias).create(pk=1)
            removed = Team.objects.using(alias).create(pk=2)
            member = Member.objects.using(alias).create(team=removed)
            cache = QuerySetCache(backend=MemoryCacheBackend())
            connect_invalidation(Member, cache=cache)
            direct = Member.objects.using(alias).filter(pk=member.pk)
            assert cache.get_or_set(direct)[0].team_id == 2
            assert cache.get(direct)[0].team_id == 2
            with patch.object(
                cache, "invalidate_model", wraps=cache.invalidate_model
            ) as invalidate:
                with transaction.atomic(using=alias):
                    removed.delete(using=alias)
                    invalidate.assert_not_called()
                assert cache.get(direct) is None
                assert [row.team_id for row in cache.get_or_set(direct)] == expected
                assert invalidate.call_args_list.count(call(Member._meta.label_lower, alias)) == 1
    finally:
        secondary.close()
        del connections[alias]
        with connection.schema_editor() as editor:
            editor.delete_model(Member)
            editor.delete_model(Team)
