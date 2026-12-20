"""Boundaries for signal subscriptions and plans with incomplete dependencies."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.db import models
from django.db.models.signals import m2m_changed
from django.test.utils import isolate_apps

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
