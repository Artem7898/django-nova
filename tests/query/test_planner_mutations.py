"""Regression checks for schema ordering, projection boundaries and plan diagnostics."""

from __future__ import annotations

from types import SimpleNamespace
from typing import ForwardRef

import pytest
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import models
from pydantic import BaseModel

from nova import NovaConfig
from nova.core.exceptions import NovaConfigurationError
from nova.query import QueryPlan, analyze_schema_for_relations, apply_plan, build_query_plan
from nova.query.planner import _split_wide_joins
from nova.query.relations import _unwrap_core_type, find_deep_relations
from tests.models import ArticleDeep, AuthorDeep, Ghost, GhostSchema, Post, Profile


class Member(BaseModel):
    name: str


class Directory(BaseModel):
    hidden: Member
    members: list[Member]
    parent: Directory | None = None
    chair: Member


Directory.model_rebuild()


class Committee(BaseModel):
    directory: Directory


class Organization(BaseModel):
    committee: Committee
    founder: Member


class Ambiguous(BaseModel):
    entries: list[Member] | list[str] | None


@pytest.mark.parametrize("key", ["select_related", "prefetch_related", "defer", "only"])
def test_each_plan_operation_is_nonempty(key):
    plan = QueryPlan(**{key: ["field"]})
    assert not plan.is_empty()
    assert str(plan) == f"QueryPlan({key}=['field'])"


def test_plan_prints_all_populated_steps():
    assert str(QueryPlan(select_related=["author"], defer=["body"])) == (
        "QueryPlan(select_related=['author'], defer=['body'])"
    )


def test_exclusion_collection_and_self_reference_do_not_hide_later_fields():
    assert find_deep_relations(Directory, exclude={"hidden"}) == {
        "select": ["chair"],
        "prefetch": ["members"],
    }


def test_ambiguous_and_unresolved_types_do_not_request_relations():
    assert find_deep_relations(Ambiguous) == {"select": [], "prefetch": []}
    assert _unwrap_core_type(ForwardRef("Pending")) is None


def test_root_exclusion_covers_all_deep_joins_and_collections():
    assert analyze_schema_for_relations(Organization, exclude=("committee",)) == {
        "select": ["founder"],
        "prefetch": [],
    }


def test_model_exclusions_apply_before_missing_relation_checks(monkeypatch):
    monkeypatch.setattr(
        Ghost,
        "_nova_config",
        NovaConfig(pydantic_schema=GhostSchema, exclude_from_pydantic=("author",)),
    )
    assert build_query_plan(Ghost).is_empty()


def test_model_without_schema_has_no_automatic_plan(monkeypatch):
    assert build_query_plan(models.Model).is_empty()
    monkeypatch.setattr(Post, "_nova_config", SimpleNamespace())
    assert build_query_plan(Post).is_empty()


def test_missing_relation_identifies_model_and_setting():
    with pytest.raises(
        NovaConfigurationError, match="relation 'author' missing on model Ghost"
    ) as exc:
        build_query_plan(Ghost)
    assert exc.value.details == {"setting": "Ghost._nova_config.pydantic_schema"}


def test_missing_primary_key_identifies_setting_and_cause(monkeypatch):
    monkeypatch.setattr(Post._meta, "pk", None)
    with pytest.raises(NovaConfigurationError, match="Post has no primary key") as exc:
        build_query_plan(Post)
    assert exc.value.details == {"setting": "Post._meta.pk"}
    assert isinstance(exc.value.__cause__, AttributeError)


def test_unrestricted_join_includes_exact_depth_without_deeper_implicit_links():
    original = ArticleDeep.objects.select_related()
    original.query.max_depth = 1
    planned = apply_plan(original, QueryPlan(select_related=["author"]))
    assert not planned._prefetch_related_lookups
    assert str(planned.query).count(" JOIN ") == 1
    assert original.query.select_related is True


@pytest.mark.django_db
def test_explicit_path_past_implicit_depth_remains_loaded(django_assert_num_queries):
    author = AuthorDeep.objects.create(name="Writer", profile=Profile.objects.create(bio="Profile"))
    ArticleDeep.objects.bulk_create([ArticleDeep(title="Story", author=author)])
    original = ArticleDeep.objects.select_related()
    original.query.max_depth = 1
    planned = apply_plan(original, QueryPlan(select_related=["author__profile"]))
    row = planned.get()
    with django_assert_num_queries(0):
        assert row.author.profile.bio == "Profile"


def test_reverse_one_to_one_projection_uses_the_relation_name():
    qs = apply_plan(Profile.objects.only("bio"), QueryPlan(select_related=["author_profile"]))
    assert qs.query.deferred_loading == ({"bio", "author_profile"}, False)
    assert "JOIN" in str(qs.query)


def test_project_only_the_necessary_connectors():
    assert Post.objects.only("author__name").auto().query.deferred_loading == (
        {"author__name"},
        False,
    )
    assert ArticleDeep.objects.only("title").auto().query.deferred_loading == (
        {"title", "author"},
        False,
    )


def test_invalid_join_does_not_hide_following_projection_connectors():
    query = Post.objects.select_related("unknown", "author").only("title").auto().query
    assert query.deferred_loading == ({"title", "author"}, False)
    with pytest.raises(FieldError, match="unknown"):
        str(query)


def test_invalid_projection_is_left_to_django():
    query = Post.objects.only("unknown__name").auto().query
    assert "unknown__name" in query.deferred_loading[0]
    with pytest.raises(FieldDoesNotExist, match="unknown"):
        str(query)


def test_join_limit_prioritizes_shallow_siblings_before_descendants():
    roots = [f"label_{index:02}" for index in range(63)]
    assert _split_wide_joins(roots) == (roots, [])
    deeper = "label_00__category"
    selected, overflow = _split_wide_joins([deeper, *roots[1:]])
    assert selected == roots
    assert overflow == [deeper]
