"""Integer M2M keys must be checked before an adapter resolves them to objects."""

import pytest
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.http import QueryDict
from import_export import fields, resources
from pydantic import BaseModel, Field
from tablib import Dataset
from tests.models import ArticleWithRelations, Author, Tag, TagSchema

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
