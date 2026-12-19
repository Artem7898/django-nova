"""P0-4: only()/defer() projection correctness."""

from __future__ import annotations

import pytest

from nova.query.planner import QueryPlan, apply_plan, build_query_plan
from tests.models import ArticleDeep, AsyncArticle, Hub, Item, Post


def test_defer_never_touches_pk_or_fk_attname() -> None:
    plan = build_query_plan(Post)
    deferred = set(plan.defer)
    assert not (deferred & {"id", "author_id", "title"})
    assert {"body", "views"} <= deferred


def test_defer_mode_executor() -> None:
    """defer(): deferred_loading holds the deferred set with flag True."""
    plan = build_query_plan(Post)
    qs = apply_plan(Post.objects.all(), plan)
    deferred, defer_flag = qs.query.deferred_loading
    assert defer_flag is True
    assert {"body", "views"} <= set(deferred)


def test_only_mode_executor() -> None:
    """only(): deferred_loading holds the LOADED set with flag False."""
    plan = QueryPlan(only=["id", "title", "author_id"])
    qs = apply_plan(Post.objects.all(), plan)
    loaded, defer_flag = qs.query.deferred_loading
    assert defer_flag is False
    assert set(loaded) == {"id", "title", "author_id"}


def test_select_related_keeps_fk_integrity() -> None:
    plan = build_query_plan(Post)
    qs = apply_plan(Post.objects.all(), plan)
    assert qs.query.select_related
    assert "author_id" not in set(qs.query.deferred_loading[0])


@pytest.mark.django_db
@pytest.mark.parametrize("columns", [(), ("title",), ("title", "hub_id")])
def test_auto_preserves_join_connectors(columns, django_assert_num_queries) -> None:
    (hub,) = Hub.objects.bulk_create([Hub(name="Root")])
    Item.objects.bulk_create([Item(title="Entry", hub=hub)])
    qs = Item.objects.select_related("hub")
    if columns:
        qs = qs.only(*columns)
    with django_assert_num_queries(1):
        item = qs.auto().get()
        assert (item.title, item.hub_id, item.hub.name) == ("Entry", hub.pk, "Root")
    assert {"hub", "hub_id"}.isdisjoint(build_query_plan(Item).defer)


def test_auto_keeps_explicit_only_columns_and_adds_needed_join_paths() -> None:
    qs = Post.objects.only("body").auto()
    loaded, deferred = qs.query.deferred_loading
    assert not deferred
    assert set(loaded) == {"body", "author"}
    assert "JOIN" in str(qs.query)

    deep = ArticleDeep.objects.only("title", "author__name").auto()
    assert "JOIN" in str(deep.query)
    assert "author__name" in deep.query.deferred_loading[0]


@pytest.mark.parametrize("field", ["author", "author_id"])
def test_auto_cancels_only_conflicting_deferrals(field) -> None:
    qs = Post.objects.defer(field, "title").auto()
    assert "JOIN" in str(qs.query)
    assert qs.query.deferred_loading == ({"title", "body", "views"}, True)


def test_async_plan_keeps_join_connectors() -> None:
    qs = AsyncArticle.objects.only("title").aauto()
    assert "JOIN" in str(qs.query)
    assert qs.query.deferred_loading == ({"title", "author"}, False)
