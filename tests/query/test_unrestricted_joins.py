"""Automatic planning must preserve the caller's unrestricted select_related()."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from tests.models import Author, AuthorDeep, AuthorDeepSchema, Post, PostSchema, Profile


class Byline(BaseModel):
    author: AuthorDeepSchema


class GuestByline(Byline):
    guest: AuthorDeepSchema | None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("schema", [Byline, GuestByline])
@isolate_apps()
def test_unrestricted_join_keeps_both_required_foreign_keys(schema, django_assert_num_queries):
    class Story(NovaModel):
        author = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+")
        editor = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+")
        guest = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+", null=True)
        _nova_config = NovaConfig(pydantic_schema=schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    author, editor, guest = AuthorDeep.objects.bulk_create(
        [
            AuthorDeep(name=name, profile=Profile.objects.create(bio=name))
            for name in ("A", "B", "C")
        ]
    )
    with connection.schema_editor() as ddl:
        ddl.create_model(Story)
    try:
        Story.objects.bulk_create(
            [Story(author=author, editor=editor, guest=guest) for _ in range(3)]
        )

        def verify(rows):
            assert len(rows) == 3
            for row in rows:
                assert row.editor.profile.bio == "B"
                dto = row.to_pydantic()
                assert dto.author.profile.bio == "A"
                if schema is GuestByline:
                    assert dto.guest.profile.bio == "C"

        query = Story.objects.select_related().auto()
        rows = list(query)
        with django_assert_num_queries(0):
            verify(rows)
        with django_assert_num_queries(1):
            verify(list(query.all().iterator()))

        async def load_and_check():
            verify(await Story.async_objects.select_related().aauto().alist())

        async_to_sync(load_and_check)()
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Story)


class FeaturedSchema(BaseModel):
    post: PostSchema | None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["only", "defer"])
@isolate_apps()
def test_nullable_joins_preserve_projections_and_implicit_paths(method, django_assert_num_queries):
    class Featured(NovaModel):
        editor = models.ForeignKey(AuthorDeep, on_delete=models.CASCADE, related_name="+")
        post = models.ForeignKey(Post, null=True, on_delete=models.SET_NULL, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=FeaturedSchema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    editor = AuthorDeep.objects.create(name="A", profile=Profile.objects.create(bio="Editor"))
    author = Author.objects.create(name="Writer")
    (post,) = Post.objects.bulk_create([Post(title="News", body="Details", author=author)])
    with connection.schema_editor() as ddl:
        ddl.create_model(Featured)
    try:
        Featured.objects.bulk_create([Featured(editor=editor, post=post), Featured(editor=editor)])

        def project(manager):
            query = manager.order_by("pk").select_related()
            return query.only("post_id__title") if method == "only" else query.defer("post__body")

        def verify(rows):
            first, second = rows
            assert first.post.get_deferred_fields() == (
                {"body", "views"} if method == "only" else {"body"}
            )
            assert first.editor.profile.bio == "Editor"
            assert first.to_pydantic().post.author.name == "Writer"
            assert second.post is None

        verify(list(project(Featured.objects).auto()))
        with django_assert_num_queries(1):
            verify(project(Featured.objects).auto().iterator())

        async def load_and_check():
            verify(await project(Featured.async_objects).aauto().alist())

        async_to_sync(load_and_check)()
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Featured)
