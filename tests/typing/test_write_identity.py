"""An edit must never move to another row inside a validation hook or signal."""

from contextlib import contextmanager
from contextvars import copy_context
from uuid import uuid4

import pytest
from django.db import connection, models
from django.db.models import F
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, Author, Tag

pytestmark = pytest.mark.django_db


class EntryInput(BaseModel):
    title: str
    views: int


class KeyedEntry(NovaModel):
    slug = models.CharField(primary_key=True, max_length=40)
    title = models.CharField(max_length=40)
    views = models.IntegerField(default=1)
    _nova_config = NovaConfig(pydantic_schema=EntryInput)

    class Meta:
        app_label = "tests"


class EntryView(ModelViewSet):
    queryset = KeyedEntry.objects.all()
    serializer_class = to_drf_serializer(KeyedEntry)


@pytest.fixture
def entries():
    KeyedEntry.objects.create(slug="alpha", title="Draft")
    KeyedEntry.objects.create(slug="beta", title="Published", views=9)
    return KeyedEntry.objects.order_by("slug")


@contextmanager
def redirect_on_save(key):
    def redirect(instance, **kwargs):
        instance.pk = key

    pre_save.connect(redirect, sender=KeyedEntry)
    try:
        yield
    finally:
        pre_save.disconnect(redirect, sender=KeyedEntry)


def assert_unchanged(entries, queries):
    assert not any(q["sql"].startswith(("INSERT ", "UPDATE ")) for q in queries)
    assert list(entries.values_list("slug", "title", "views")) == [
        ("alpha", "Draft", 1),
        ("beta", "Published", 9),
    ]


@pytest.mark.parametrize("mode", ["full", "partial", "deferred"])
def test_clean_cannot_redirect_an_existing_write(entries, monkeypatch, mode):
    row = (entries.only("title") if mode == "deferred" else entries).get(pk="alpha")
    row.title = "Beta"
    monkeypatch.setattr(KeyedEntry, "clean", lambda self: setattr(self, "slug", self.title.lower()))

    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError):
        row.save(update_fields=["title"] if mode == "partial" else None)

    assert row.pk == "alpha"
    assert_unchanged(entries, queries)


@pytest.mark.parametrize("hook", ["clean", "signal"])
def test_redirected_patch_returns_bad_request_without_a_write(entries, monkeypatch, hook):
    if hook == "clean":
        monkeypatch.setattr(KeyedEntry, "clean", lambda self: setattr(self, "slug", "beta"))
    request = APIRequestFactory().patch("/", {"title": "edited"}, format="json")
    view = EntryView.as_view({"patch": "partial_update"})

    with CaptureQueriesContext(connection) as queries:
        if hook == "signal":
            with redirect_on_save("beta"):
                response = view(request, pk="alpha")
        else:
            response = view(request, pk="alpha")

    assert response.status_code == 400
    assert_unchanged(entries, queries)


@pytest.mark.parametrize("target", ["beta", None])
@pytest.mark.parametrize("expression", [False, True])
def test_signal_cannot_redirect_or_erase_the_key(entries, target, expression):
    row = entries.get(pk="alpha")
    row.title = "edited"
    if expression:
        row.views = original = F("views")

    with (
        redirect_on_save(target),
        CaptureQueriesContext(connection) as queries,
        pytest.raises(NovaValidationError),
    ):
        row.save(update_fields=["title", "views"] if expression else None)

    assert row.pk == "alpha"
    if expression:
        assert row.views is original
    assert_unchanged(entries, queries)

    row.save(update_fields=["title", "views"] if expression else ["title"])
    assert entries.get(pk="alpha").title == "edited"
    assert entries.get(pk="beta").title == "Published"


def test_save_allows_new_keys_and_changes_chosen_before_save(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(KeyedEntry, "clean", lambda self: setattr(self, "slug", self.slug.lower()))
        row = KeyedEntry(slug="FIRST", title="original")
        row.save()
    assert row.pk == "first"
    row.pk = "second"
    row.title = "copy"
    row.save()

    assert dict(KeyedEntry.objects.values_list("slug", "title")) == {
        "first": "original",
        "second": "copy",
    }


class EntryRevision(KeyedEntry):
    revision = models.IntegerField(default=1)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("deferred", [False, True])
def test_inherited_key_cannot_redirect_the_parent_table(monkeypatch, deferred):
    row = EntryRevision.objects.create(slug="alpha", title="Draft")
    KeyedEntry.objects.create(slug="beta", title="Published", views=9)
    if deferred:
        row = EntryRevision.objects.only("title").get(pk=row.pk)
    row.title = "edited"
    monkeypatch.setattr(EntryRevision, "clean", lambda self: setattr(self, "slug", "beta"))

    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError):
        row.save(update_fields=["title"])

    assert row.pk == row.slug == "alpha"
    assert_unchanged(KeyedEntry.objects.order_by("slug"), queries)


def test_nested_save_does_not_disarm_the_outer_guard(entries):
    row = entries.get(pk="alpha")
    row.title = "edited"

    def nested_save(instance, **kwargs):
        if instance is row:
            other = entries.get(pk="beta")
            other.views = 12
            other.save(update_fields=["views"])
            row.slug = "beta"

    pre_save.connect(nested_save, sender=KeyedEntry)
    try:
        with pytest.raises(NovaValidationError):
            row.save(update_fields=["title"])
    finally:
        pre_save.disconnect(nested_save, sender=KeyedEntry)

    assert row.pk == "alpha"
    assert list(entries.values_list("title", "views")) == [("Draft", 1), ("Published", 9)]


if hasattr(models, "CompositePrimaryKey"):

    class LocalEntry(NovaModel):
        pk = models.CompositePrimaryKey("tenant", "number")
        tenant = models.IntegerField()
        number = models.IntegerField()
        title = models.CharField(max_length=40)

        class Meta:
            app_label = "tests"

    def test_composite_key_component_cannot_change_in_clean(monkeypatch):
        row = LocalEntry.objects.create(tenant=1, number=1, title="first")
        LocalEntry.objects.create(tenant=2, number=1, title="second")
        row.title = "edited"
        monkeypatch.setattr(LocalEntry, "clean", lambda self: setattr(self, "tenant", 2))

        with pytest.raises(NovaValidationError):
            row.save(update_fields=["title"])

        assert row.pk == (1, 1)
        assert list(LocalEntry.objects.order_by("tenant").values_list("title", flat=True)) == [
            "first",
            "second",
        ]


def test_a_copied_signal_context_expires_with_the_save(entries):
    contexts = []

    def remember_context(**kwargs):
        contexts.append(copy_context())

    row = entries.get(pk="alpha")
    pre_save.connect(remember_context, sender=KeyedEntry)
    try:
        row.save(update_fields=["title"])
    finally:
        pre_save.disconnect(remember_context, sender=KeyedEntry)

    row.pk = "gamma"
    contexts[0].run(row.save, force_insert=True)
    assert entries.get(pk="gamma").title == "Draft"


class NumericEntry(NovaModel):
    title = models.CharField(max_length=40)

    class Meta:
        app_label = "tests"


class TokenEntry(NovaModel):
    id = models.UUIDField(primary_key=True, default=uuid4)
    title = models.CharField(max_length=40)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("model", [NumericEntry, TokenEntry])
def test_django_can_normalize_the_same_primary_key(model):
    row = model.objects.create(title="first")
    key = row.pk
    row.pk = str(key)
    row.title = "second"
    row.save()

    assert row.pk == key
    assert model.objects.values_list("pk", "title").get() == (key, "second")


class NumericRevision(NumericEntry):
    revision = models.IntegerField(default=1)

    class Meta:
        app_label = "tests"


def test_signal_cannot_target_a_different_deferred_parent():
    row = NumericRevision.objects.create(title="first")
    other = NumericRevision.objects.create(title="second")
    row = NumericRevision.objects.only("title").get(pk=row.pk)
    row.title = "edited"
    deferred = row.get_deferred_fields()

    def redirect(instance, **kwargs):
        instance.id = other.pk

    pre_save.connect(redirect, sender=NumericRevision)
    try:
        with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError):
            row.save(update_fields=["title"])
    finally:
        pre_save.disconnect(redirect, sender=NumericRevision)

    assert not any(q["sql"].startswith(("UPDATE ", "INSERT ")) for q in queries)
    assert row.get_deferred_fields() == deferred
    assert list(NumericEntry.objects.order_by("id").values_list("title", flat=True)) == [
        "first",
        "second",
    ]


def test_link_only_patch_cannot_redirect_the_relation_in_clean(monkeypatch):
    author = Author.objects.create(name="author")
    first, second = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title=title, author=author) for title in ("one", "two")]
    )
    tags = [Tag.objects.create(name=name) for name in ("original", "other", "new")]
    first.tags.add(tags[0])
    second.tags.add(tags[1])
    form = to_drf_serializer(ArticleWithRelations)(first, data={"tags": [tags[2].pk]}, partial=True)
    form.is_valid(raise_exception=True)
    monkeypatch.setattr(ArticleWithRelations, "clean", lambda self: setattr(self, "pk", second.pk))

    with CaptureQueriesContext(connection) as queries, pytest.raises(ValidationError):
        form.save()

    assert not any(q["sql"].startswith(("UPDATE ", "INSERT ", "DELETE ")) for q in queries)
    assert first.tags.get() == tags[0]
    assert second.tags.get() == tags[1]
