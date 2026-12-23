"""Integer M2M keys must be checked before an adapter resolves them to objects."""

from contextlib import contextmanager
from decimal import Decimal

import pytest
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import connection, models
from django.http import QueryDict
from django.test.utils import isolate_apps
from import_export import fields, resources
from pydantic import BaseModel, Field
from tablib import Dataset
from tests.models import ArticleWithRelations, Author, Tag, TagSchema

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer
from nova.ecosystem._import_export import IntegerManyToManyWidget


class ArticleTags(resources.ModelResource):
    tags = fields.Field(
        column_name="tags",
        attribute="tags",
        widget=IntegerManyToManyWidget(Tag),
    )

    class Meta:
        model = ArticleWithRelations
        fields = ("id", "title", "tags")


@pytest.fixture
def tagged_article(db):
    author = Author.objects.create(name="Writer")
    (article,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="Story", author=author)]
    )
    # The truncated key must exist or a lossy lookup could go unnoticed.
    Tag.objects.bulk_create([Tag(pk=pk, name=f"Tag {pk}") for pk in (0, 1, 7, 9)])
    article.tags.add(9)
    return article


@pytest.mark.parametrize(
    ("row", "error", "expected"),
    [
        pytest.param({"tags": 1.5}, "invalid_choice", {9}, id="reject-fractional-pk"),
        pytest.param({"tags": "1.0"}, "invalid_pk_value", {9}, id="reject-decimal-text"),
        pytest.param({"tags": " 7 "}, None, {7}, id="trim-integer-text"),
        pytest.param({"tags": ""}, "invalid_pk_value", {9}, id="reject-blank-cell"),
        pytest.param({}, None, {9}, id="omitted-keeps-links"),
        pytest.param({"tags": []}, None, set(), id="explicit-empty-list-clears-links"),
        pytest.param({"tags": 2**63}, "invalid_choice", {9}, id="overflow"),
        pytest.param({"tags": "9" * 5000}, "invalid_choice", {9}, id="long-number"),
        pytest.param({"tags": " +007 "}, None, {7}, id="signed-key"),
        pytest.param({"tags": 0}, None, {0}, id="zero-is-a-key"),
        pytest.param({"tags": None}, "invalid_choice", {9}, id="null-is-not-clear"),
        pytest.param({"tags": "1,,7"}, "invalid_pk_value", {9}, id="empty-token"),
        pytest.param({"tags": [1, True]}, "invalid_choice", {9}, id="bool-before-deduplication"),
        pytest.param({"tags": [7, 1.5]}, "invalid_choice", {9}, id="mixed-fraction"),
        pytest.param({"tags": [" 7 ", 7]}, None, {7}, id="trim-and-deduplicate"),
        pytest.param({"tags": 1}, None, {1}, id="accept-integer-pk"),
        pytest.param({"tags": [1, 7]}, None, {1, 7}, id="replace-from-list"),
        pytest.param({"tags": "1, 7"}, None, {1, 7}, id="replace-multiple-links"),
        pytest.param({"tags": "7,999"}, "invalid_choice", {9}, id="reject-partial-match"),
    ],
)
def test_m2m_patch_validates_original_keys_before_replacing_links(
    tagged_article, row, error, expected
):
    resource = ArticleTags()
    if error is None:
        resource.save_m2m(tagged_article, row)
    else:
        with pytest.raises(ValidationError) as exc:
            resource.save_m2m(tagged_article, row)
        assert exc.value.code == error

    stored = ArticleWithRelations.objects.get(pk=tagged_article.pk)
    assert set(stored.tags.values_list("pk", flat=True)) == expected


class ArticleInput(BaseModel):
    title: str
    tags: list[TagSchema] = Field(default_factory=list)


@pytest.mark.parametrize(
    ("data", "valid", "expected"),
    [
        pytest.param({"tags": [1.5]}, False, {9}, id="fraction"),
        pytest.param({"tags": ["1.0"]}, False, {9}, id="decimal-text"),
        pytest.param({"tags": [" 7 "]}, True, {7}, id="trim"),
        pytest.param({"tags": [""]}, False, {9}, id="blank-element"),
        pytest.param({"tags": ""}, False, {9}, id="blank-cell"),
        pytest.param({}, True, {9}, id="omitted"),
        pytest.param({"tags": []}, True, set(), id="clear"),
        pytest.param({"tags": {}}, False, {9}, id="mapping-is-not-clear"),
        pytest.param({"tags": [1, 7.5]}, False, {9}, id="no-partial-write"),
        pytest.param({"tags": [0, 7]}, True, {0, 7}, id="zero"),
        pytest.param({"tags": [True]}, False, {9}, id="boolean"),
        pytest.param({"tags": [float("inf")]}, False, {9}, id="infinite"),
        pytest.param({"tags": [7, 999]}, False, {9}, id="unknown"),
    ],
)
def test_generated_serializer_checks_integer_m2m_before_lookup(
    tagged_article, monkeypatch, data, valid, expected
):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    monkeypatch.setattr(ArticleWithRelations._meta.get_field("tags"), "blank", True)
    serializer = to_drf_serializer(ArticleWithRelations)(tagged_article, data=data, partial=True)
    assert serializer.is_valid() is valid, serializer.errors
    if valid:
        serializer.save()
    else:
        assert "tags" in serializer.errors
    stored = ArticleWithRelations.objects.get(pk=tagged_article.pk)
    assert set(stored.tags.values_list("pk", flat=True)) == expected


def test_required_m2m_rejects_clear(tagged_article, monkeypatch):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    serializer = to_drf_serializer(ArticleWithRelations)(
        tagged_article, data={"tags": []}, partial=True
    )
    assert not serializer.is_valid()
    assert serializer.errors["tags"][0].code == "empty"
    assert list(tagged_article.tags.values_list("pk", flat=True)) == [9]


def test_import_widget_respects_separator_and_requires_pk(tagged_article):
    widget = IntegerManyToManyWidget(Tag, separator=";")
    assert set(widget.clean("7; 1").values_list("pk", flat=True)) == {1, 7}
    with pytest.raises(ImproperlyConfigured):
        IntegerManyToManyWidget(Tag, field="name").clean("1")


@pytest.mark.parametrize(("value", "valid"), [("1, 7", True), (1.5, False), ("", False)])
def test_dataset_import_rolls_back_rejected_tag_changes(tagged_article, monkeypatch, value, valid):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    dataset = Dataset([tagged_article.pk, "Updated", value], headers=["id", "title", "tags"])
    result = ArticleTags().import_data(
        dataset, use_transactions=True, rollback_on_validation_errors=True
    )
    assert not result.has_errors(), result.row_errors()
    assert result.has_validation_errors() is not valid
    stored = ArticleWithRelations.objects.get(pk=tagged_article.pk)
    assert stored.title == ("Updated" if valid else "Story")
    assert set(stored.tags.values_list("pk", flat=True)) == ({1, 7} if valid else {9})


def test_html_patch_checks_every_submitted_key(tagged_article, monkeypatch):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    data = QueryDict("tags=1.5&tags=7")
    serializer = to_drf_serializer(ArticleWithRelations)(tagged_article, data=data, partial=True)
    assert not serializer.is_valid()
    assert "tags" in serializer.errors
    assert list(tagged_article.tags.values_list("pk", flat=True)) == [9]


@pytest.mark.parametrize(
    "keys", [[1.5], [1, 7.5], [""], "", [7, 999], [Author(pk=1), 7], [Tag(pk=1.5)], [Tag(pk=999)]]
)
def test_save_overrides_cannot_replace_links_after_validation(tagged_article, monkeypatch, keys):
    from rest_framework.exceptions import ValidationError as DRFValidationError

    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    serializer = to_drf_serializer(ArticleWithRelations)(
        tagged_article, data={"title": "Rejected"}, partial=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(DRFValidationError) as exc:
        serializer.save(tags=keys)
    assert "tags" in exc.value.detail
    stored = ArticleWithRelations.objects.get(pk=tagged_article.pk)
    assert stored.title == "Story"
    assert list(stored.tags.values_list("pk", flat=True)) == [9]


@pytest.mark.parametrize("source", ["instances", "keys", "queryset"])
def test_save_overrides_accept_valid_selections(tagged_article, monkeypatch, source):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    serializer = to_drf_serializer(ArticleWithRelations)(tagged_article, data={}, partial=True)
    serializer.is_valid(raise_exception=True)
    tags = Tag.objects.filter(pk__in=[1, 7])
    if source == "instances":
        tags = list(tags)
    elif source == "keys":
        tags = [1, " 7 "]
    serializer.save(tags=tags)
    assert set(tagged_article.tags.values_list("pk", flat=True)) == {1, 7}


def test_invalid_m2m_create_fails_before_saving_an_article(tagged_article, monkeypatch):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    serializer = to_drf_serializer(ArticleWithRelations)(data={"title": "New", "tags": [1.5]})
    assert not serializer.is_valid()
    assert "tags" in serializer.errors
    assert ArticleWithRelations.objects.count() == 1


def test_custom_read_only_relation_retains_drf_behavior(tagged_article, monkeypatch):
    from rest_framework import serializers

    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)

    class ReadOnlyTags(to_drf_serializer(ArticleWithRelations)):
        tags = serializers.PrimaryKeyRelatedField(many=True, read_only=True)

    serializer = ReadOnlyTags(tagged_article, data={"tags": [1.5]}, partial=True)
    serializer.is_valid(raise_exception=True)
    assert "tags" not in serializer.validated_data
    serializer.save()
    assert list(tagged_article.tags.values_list("pk", flat=True)) == [9]


_NUMERIC_KEYS = [
    pytest.param(1.0, {1}, id="whole-float"),
    pytest.param(-0.0, {0}, id="negative-zero"),
    pytest.param(Decimal("7.00"), {7}, id="whole-decimal"),
    pytest.param([1.0, Decimal("1"), " +007 "], {1, 7}, id="equivalent-keys"),
    pytest.param([7.0, 1.5], None, id="fraction"),
    pytest.param([1.0, True], None, id="bool-before-deduplication"),
    pytest.param([7.0, 999.0], None, id="missing-key"),
    pytest.param(Decimal("1.00000000000000000001"), None, id="exact-fraction"),
    pytest.param(Decimal("1e-400"), None, id="tiny-fraction"),
    pytest.param(float("nan"), None, id="nan"),
    pytest.param(Decimal("sNaN"), None, id="signaling-nan"),
    pytest.param("1.0", None, id="decimal-string"),
    pytest.param("1e0", None, id="exponent-string"),
    pytest.param(" 7 ", {7}, id="integer-string"),
]


def _assert_selection(article, expected):
    stored = ArticleWithRelations.objects.get(pk=article.pk)
    assert stored.title == ("After" if expected is not None else "Story")
    assert set(stored.tags.values_list("pk", flat=True)) == (
        expected if expected is not None else {9}
    )


@pytest.mark.parametrize(("value", "expected"), _NUMERIC_KEYS)
def test_import_numeric_keys(tagged_article, monkeypatch, value, expected):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    dataset = Dataset([tagged_article.pk, "After", value], headers=["id", "title", "tags"])
    result = ArticleTags().import_data(
        dataset, use_transactions=True, rollback_on_validation_errors=True
    )
    assert not result.has_errors(), result.row_errors()
    assert result.has_validation_errors() is (expected is None)
    _assert_selection(tagged_article, expected)


@pytest.mark.parametrize(("value", "expected"), _NUMERIC_KEYS)
def test_patch_numeric_keys(tagged_article, monkeypatch, value, expected):
    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    keys = value if isinstance(value, list) else [value]
    serializer = to_drf_serializer(ArticleWithRelations)(
        tagged_article, data={"title": "After", "tags": keys}, partial=True
    )
    if expected is None:
        assert not serializer.is_valid()
        assert "tags" in serializer.errors
    else:
        serializer.is_valid(raise_exception=True)
        serializer.save()
    _assert_selection(tagged_article, expected)


@pytest.mark.parametrize(("value", "expected"), _NUMERIC_KEYS)
def test_save_numeric_keys(tagged_article, monkeypatch, value, expected):
    from rest_framework.exceptions import ValidationError as DRFValidationError

    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", ArticleInput)
    serializer = to_drf_serializer(ArticleWithRelations)(
        tagged_article, data={"title": "After"}, partial=True
    )
    serializer.is_valid(raise_exception=True)
    keys = value if isinstance(value, list) else [value]
    if expected is None:
        with pytest.raises(DRFValidationError) as exc:
            serializer.save(tags=keys)
        assert "tags" in exc.value.detail
    else:
        serializer.save(tags=keys)
    _assert_selection(tagged_article, expected)


@contextmanager
def _story_models(primary_key):
    class Label(models.Model):
        code = primary_key
        name = models.CharField(max_length=32, default="Label")

        class Meta:
            app_label = "tests"

    class Story(NovaModel):
        title = models.CharField(max_length=80)
        tags = models.ManyToManyField(Label)
        _nova_config = NovaConfig(pydantic_schema=ArticleInput)

        class Meta:
            app_label = "tests"

    with connection.schema_editor() as editor:
        editor.create_model(Label)
        editor.create_model(Story)
    try:
        yield Label, Story
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Story)
            editor.delete_model(Label)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("via", ["payload", "save"])
@isolate_apps("tests")
def test_m2m_string_keys_preserve_identity(via):
    with _story_models(models.CharField(primary_key=True, max_length=32)) as (
        label_model,
        story_model,
    ):
        keys = ["1.0", "1", "001", " 7 ", "1.5", "1e0"]
        label_model.objects.bulk_create([label_model(pk=key) for key in [*keys, "7"]])
        story = story_model.objects.create(title="Before")
        story.tags.add("7")
        serializer_class = to_drf_serializer(story_model)
        for key in keys:
            data = {"tags": [key]} if via == "payload" else {}
            serializer = serializer_class(story, data=data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save(**({"tags": [key]} if via == "save" else {}))
            stored = story_model.objects.get(pk=story.pk)
            assert list(stored.tags.values_list("pk", flat=True)) == [key]


@pytest.mark.django_db(transaction=True)
@isolate_apps("tests")
def test_rounded_float_cannot_select_an_adjacent_bigint_key():
    with _story_models(models.BigIntegerField(primary_key=True)) as (label_model, story_model):
        key = 2**53 + 1
        label_model.objects.bulk_create([label_model(pk=key - 1), label_model(pk=key)])
        story = story_model.objects.create(title="Before")
        serializer_class = to_drf_serializer(story_model)
        widget = IntegerManyToManyWidget(label_model)

        precise = Decimal(key)
        assert widget.clean(precise).get().pk == key
        serializer = serializer_class(story, data={"tags": [precise]}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        assert story.tags.get().pk == key

        rounded = float(key)
        assert rounded == key - 1
        with pytest.raises(ValidationError):
            widget.clean(rounded)
        serializer = serializer_class(story, data={"tags": [rounded]}, partial=True)
        assert not serializer.is_valid()
        assert "tags" in serializer.errors
        assert story_model.objects.get(pk=story.pk).tags.get().pk == key
