"""Repeated schema types on independent foreign keys must load both subtrees."""

from __future__ import annotations

import asyncio

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from tests.models import AuthorDeep, AuthorDeepSchema, Profile


class Byline(BaseModel):
    author: AuthorDeepSchema
    editor: AuthorDeepSchema


class ReversedByline(BaseModel):
    editor: AuthorDeepSchema
    author: AuthorDeepSchema


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("schema", "count"), [(Byline, 3), (ReversedByline, 30)])
@isolate_apps()
def test_auto_loads_both_sibling_paths(schema, count, django_assert_num_queries):
    class Story(NovaModel):
        author = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+")
        editor = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=schema)

        class Meta:
            app_label = "tests"

    writer, editor = AuthorDeep.objects.bulk_create(
        [AuthorDeep(name=name, profile=Profile.objects.create(bio=name)) for name in ("A", "B")]
    )
    with connection.schema_editor() as ddl:
        ddl.create_model(Story)
    try:
        Story.objects.bulk_create([Story(author=writer, editor=editor) for _ in range(count)])
        with django_assert_num_queries(1):
            rows = list(Story.objects.all().auto())
        with django_assert_num_queries(0):
            bylines = [row.to_pydantic() for row in rows]
        assert [(b.author.profile.bio, b.editor.profile.bio) for b in bylines] == [
            ("A", "B")
        ] * count

        # Use fresh instances so the synchronous check cannot prime lazy attributes.
        fresh = list(Story.objects.all().auto())

        async def serialize():
            return [row.to_pydantic() for row in fresh]

        assert asyncio.run(serialize()) == bylines
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Story)
