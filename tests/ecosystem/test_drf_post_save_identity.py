"""A post-save hook must not redirect deferred serializer relationship writes."""

import pytest
from django.db import connection
from django.db.models.signals import post_save
from django.test.utils import CaptureQueriesContext
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, Author, Tag

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("direct", [False, True], ids=["save", "update"])
@pytest.mark.parametrize("clear_key", [False, True], ids=["redirect", "erase"])
def test_post_save_cannot_redirect_pending_links(direct, clear_key):
    author = Author.objects.create(name="author")
    left, right = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title=title, author=author) for title in ("first", "second")]
    )
    tags = [Tag.objects.create(name=name) for name in ("left", "right", "replacement")]
    left.tags.add(tags[0])
    right.tags.add(tags[1])
    key = left.pk
    form = to_drf_serializer(ArticleWithRelations)(
        left, data={"title": "edited", "tags": [tags[2].pk]}, partial=True
    )
    form.is_valid(raise_exception=True)

    def redirect(instance, **kwargs):
        instance.pk = None if clear_key else right.pk

    post_save.connect(redirect, sender=ArticleWithRelations)
    try:
        with CaptureQueriesContext(connection) as queries, pytest.raises(ValidationError) as error:
            if direct:
                form.update(left, form.validated_data)
            else:
                form.save()
    finally:
        post_save.disconnect(redirect, sender=ArticleWithRelations)

    assert error.value.get_codes() == {"id": ["immutable"]}
    assert form.instance.pk == left.pk == key
    assert any(q["sql"].startswith("UPDATE ") for q in queries)
    assert not any(q["sql"].startswith(("INSERT ", "DELETE ")) for q in queries)
    assert list(ArticleWithRelations.objects.order_by("pk").values_list("title", "tags__name")) == [
        ("first", "left"),
        ("second", "right"),
    ]

    # The restored target remains usable when the offending hook is disconnected.
    form.save()
    assert list(ArticleWithRelations.objects.order_by("pk").values_list("title", "tags__name")) == [
        ("edited", "replacement"),
        ("second", "right"),
    ]


def test_links_allow_normalization_of_the_same_integer_key():
    author = Author.objects.create(name="author")
    (row,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="before", author=author)]
    )
    tag = Tag.objects.create(name="after")
    key = row.pk
    row.pk = str(key)
    form = to_drf_serializer(ArticleWithRelations)(
        row, data={"title": "edited", "tags": [tag.pk]}, partial=True
    )
    form.is_valid(raise_exception=True)
    form.save()

    assert row.pk == key
    assert row.tags.get() == tag


def test_patch_rolls_back_scalar_and_link_updates_when_post_save_changes_the_key():
    class ArticleView(ModelViewSet):
        queryset = ArticleWithRelations.objects.all()
        serializer_class = to_drf_serializer(ArticleWithRelations)

    author = Author.objects.create(name="author")
    first, second = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title=title, author=author) for title in ("first", "second")]
    )
    first.tags.add(Tag.objects.create(name="left"))
    second.tags.add(Tag.objects.create(name="right"))
    new_tag = Tag.objects.create(name="new")
    request = APIRequestFactory().patch(
        "/", {"title": "edited", "tags": [new_tag.pk]}, format="json"
    )

    def redirect(instance, **kwargs):
        instance.pk = second.pk

    view = ArticleView.as_view({"patch": "partial_update"})
    post_save.connect(redirect, sender=ArticleWithRelations)
    try:
        response = view(request, pk=first.pk)
    finally:
        post_save.disconnect(redirect, sender=ArticleWithRelations)

    assert response.status_code == 400
    assert response.data["id"][0].code == "immutable"
    assert list(ArticleWithRelations.objects.order_by("pk").values_list("title", "tags__name")) == [
        ("first", "left"),
        ("second", "right"),
    ]
