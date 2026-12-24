"""DRF must validate the actual link selection before it writes the parent."""

import pytest
from pydantic import BaseModel, Field, model_validator
from rest_framework.exceptions import ValidationError

from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations as Article
from tests.models import Author, Tag, TagSchema


class Input(BaseModel):
    title: str
    tags: list[TagSchema] = Field(default_factory=list)


@pytest.fixture
def article(db):
    author = Author.objects.create(name="Writer")
    (row,) = Article.objects.bulk_create([Article(title="Story", author=author)])
    Tag.objects.bulk_create(
        [Tag(pk=1, name="One"), Tag(pk=7, name="Seven"), Tag(pk=9, name="Nine")]
    )
    row.tags.add(9)
    return row


@pytest.mark.parametrize("tags", [[1.5], [1, True], [999], [Tag(pk=999)]])
def test_many_rejects_invalid_save_override_before_first_insert(article, monkeypatch, tags):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Second", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError) as exc:
        serializer.save(author=article.author, tags=tags)
    assert "tags" in exc.value.detail
    assert list(Article.objects.values_list("title", flat=True)) == ["Story"]


def test_many_reuses_validated_generator_for_each_item(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Second", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    saved = serializer.save(author=article.author, tags=iter([" +001 "]))
    assert [row.tags.get().pk for row in saved] == [1, 1]


class Domain(Input):
    @model_validator(mode="after")
    def check_visibility(self):
        if self.title == "Draft" and any(tag.name == "Nine" for tag in self.tags):
            raise ValueError("Draft articles cannot be public")
        return self


@pytest.mark.parametrize("via", ["payload", "override"])
def test_minimum_selection_counts_distinct_persisted_links(article, monkeypatch, via):
    class Pair(Input):
        tags: list[TagSchema] = Field(min_length=2)

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Pair)
    duplicates = [1, " +001 "]
    data = {"title": "Edited", "tags": duplicates if via == "payload" else [1, 7]}
    serializer = to_drf_serializer(Article)(article, data=data, partial=True)
    if via == "payload":
        assert not serializer.is_valid()
        assert "tags" in serializer.errors
    else:
        serializer.is_valid(raise_exception=True)
        with pytest.raises(ValidationError) as error:
            serializer.save(tags=duplicates)
        assert "tags" in error.value.detail
    article.refresh_from_db()
    assert article.title == "Story"
    assert article.tags.get().pk == 9


@pytest.mark.parametrize("custom", [False, True])
def test_orm_checks_persisted_cardinality_only_for_generated_fields(article, monkeypatch, custom):
    from rest_framework import serializers

    sizes = []

    class Track(Input):
        @model_validator(mode="after")
        def record_size(self):
            sizes.append(len(self.tags))
            return self

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Track)
    generated = to_drf_serializer(Article)

    class Custom(generated):
        tags = serializers.PrimaryKeyRelatedField(many=True, queryset=Tag.objects.all())

    serializer_class = Custom if custom else generated
    serializer = serializer_class(article, data={"tags": [1, " 1 "]}, partial=True)
    serializer.is_valid(raise_exception=True)
    assert len(serializer.validated_data["tags"]) == 2
    sizes.clear()
    serializer.save()
    assert sizes and set(sizes) == ({2} if custom else {1})
    assert article.tags.get().pk == 1


def test_patch_validates_omitted_m2m_without_overwriting_it(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer_class = to_drf_serializer(Article)
    rejected = serializer_class(article, data={"title": "Draft"}, partial=True)
    assert not rejected.is_valid()
    assert "non_field_errors" in rejected.errors
    accepted = serializer_class(article, data={"title": "Edit"}, partial=True)
    accepted.is_valid(raise_exception=True)
    assert "tags" not in accepted.validated_data
    accepted.save()
    article.refresh_from_db()
    assert article.title == "Edit"
    assert article.tags.get().pk == 9


@pytest.mark.parametrize(
    ("data", "override"),
    [
        ({"title": "Draft", "tags": [7]}, {"tags": [9]}),
        ({"title": "Edit", "tags": [9]}, {"title": "Draft"}),
    ],
)
def test_save_rechecks_final_domain_rule(article, monkeypatch, data, override):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer = to_drf_serializer(Article)(article, data=data, partial=True)
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError) as exc:
        serializer.save(**override)
    assert "non_field_errors" in exc.value.detail
    article.refresh_from_db()
    assert article.title == "Story"
    assert article.tags.get().pk == 9


def test_batch_validates_every_final_selection_before_save(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Draft", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError):
        serializer.save(author=article.author, tags=[9])
    assert list(Article.objects.values_list("title", flat=True)) == ["Story"]


def test_required_nested_selection_reaches_orm_for_create_and_patch(article):
    serializer_class = to_drf_serializer(Article)
    create = serializer_class(data={"title": "Created", "author": article.author_id, "tags": [1]})
    create.is_valid(raise_exception=True)
    saved = create.save()
    assert saved.tags.get().pk == 1

    patch = serializer_class(saved, data={"title": "Renamed"}, partial=True)
    patch.is_valid(raise_exception=True)
    assert "tags" not in patch.validated_data
    patch.save()
    saved.refresh_from_db()
    assert saved.title == "Renamed"
    assert saved.tags.get().pk == 1

    replace = serializer_class(saved, data={"tags": [7]}, partial=True)
    replace.is_valid(raise_exception=True)
    replace.save()
    assert saved.tags.get().pk == 7


def test_many_creates_keep_required_nested_selections_separate(article):
    serializer = to_drf_serializer(Article)(
        data=[
            {"title": "One", "author": article.author_id, "tags": [1]},
            {"title": "Two", "author": article.author_id, "tags": [7]},
        ],
        many=True,
    )
    serializer.is_valid(raise_exception=True)
    saved = serializer.save()
    assert [row.tags.get().pk for row in saved] == [1, 7]


def test_failed_save_does_not_leak_selection_to_the_next_write(article, monkeypatch):
    from django.core.exceptions import ValidationError as DjangoValidationError

    from nova.core.exceptions import NovaValidationError

    serializer = to_drf_serializer(Article)(article, data={"tags": [7]}, partial=True)
    serializer.is_valid(raise_exception=True)

    def reject():
        raise DjangoValidationError("Rejected by clean")

    with monkeypatch.context() as patch:
        patch.setattr(article, "clean", reject)
        with pytest.raises(NovaValidationError, match="Django model validation"):
            serializer.save()

    article.title = "Next write"
    # A direct save still has no pending links. It must not borrow the
    # proposal of a failed DRF request on the same Python object.
    with pytest.raises(NovaValidationError) as exc:
        article.save()
    assert exc.value.details["tags"] == "missing"
    article.refresh_from_db()
    assert article.title == "Story"
    assert article.tags.get().pk == 9


def test_manager_side_effect_cannot_borrow_another_instances_required_links(article, monkeypatch):
    from nova.core.exceptions import NovaValidationError

    manager = Article._default_manager
    create = manager.create
    calls = []

    def create_with_side_effect(**kwargs):
        calls.append(kwargs["title"])
        unrelated = Article(title="Other", author=article.author)
        with pytest.raises(NovaValidationError) as exc:
            unrelated.save()
        assert exc.value.details["tags"] == "missing"
        return create(**kwargs)

    monkeypatch.setattr(manager, "create", create_with_side_effect)
    serializer = to_drf_serializer(Article)(
        data={"title": "New", "author": article.author_id, "tags": [7]}
    )
    serializer.is_valid(raise_exception=True)
    saved = serializer.save()
    assert calls == ["New"]
    assert saved.tags.get().pk == 7
    assert not Article.objects.filter(title="Other").exists()


def test_saved_instance_with_integer_text_key_remains_untouched(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    (tag,) = Tag.objects.bulk_create([Tag(pk="8", name="Eight")])
    assert tag.pk == "8"
    serializer = to_drf_serializer(Article)(article, data={}, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save(tags=[tag])
    assert article.tags.get().pk == 8
    assert tag.pk == "8"


def test_instance_override_checks_persisted_domain_values(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    tag = Tag.objects.get(pk=9)
    tag.name = "Uncommitted edit"
    serializer = to_drf_serializer(Article)(
        article, data={"title": "Draft", "tags": [7]}, partial=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError):
        serializer.save(tags=[tag])
    article.refresh_from_db()
    assert article.title == "Story"
    assert article.tags.get().name == "Nine"
    assert tag.name == "Uncommitted edit"


def test_custom_many_field_parses_its_input_before_schema_validation(article, monkeypatch):
    from rest_framework import serializers

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    generated = to_drf_serializer(Article)

    class TagsCSV(serializers.ManyRelatedField):
        def to_internal_value(self, data):
            return super().to_internal_value(data.split(","))

    class Custom(generated):
        tags = TagsCSV(
            child_relation=serializers.PrimaryKeyRelatedField(queryset=Tag.objects.all())
        )

    rejected = Custom(article, data={"title": "Draft", "tags": "1,9"}, partial=True)
    assert not rejected.is_valid()
    assert "non_field_errors" in rejected.errors
    accepted = Custom(article, data={"title": "Draft", "tags": "1,7"}, partial=True)
    accepted.is_valid(raise_exception=True)
    accepted.save()
    article.refresh_from_db()
    assert article.title == "Draft"
    assert set(article.tags.values_list("pk", flat=True)) == {1, 7}

    # The default parser still requires a list and checks every original key.
    for value in ("1,7", [1.5]):
        ordinary = generated(article, data={"tags": value}, partial=True)
        assert not ordinary.is_valid()
        assert "tags" in ordinary.errors


@pytest.mark.parametrize("operation", ["patch", "create", "many"])
def test_save_rechecks_selected_targets_after_validation(article, monkeypatch, operation):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    cls = to_drf_serializer(Article)
    values = {"title": "Draft", "tags": [7]}
    if operation == "many":
        request = cls(data=[{"title": "Allowed", "tags": [1]}, values], many=True)
    elif operation == "create":
        request = cls(data=values)
    else:
        request = cls(article, data=values, partial=True)
    request.is_valid(raise_exception=True)

    # A separate write invalidates the tag after DRF resolved its primary key.
    Tag.objects.filter(pk=7).update(name="Nine")
    with pytest.raises(ValidationError) as error:
        request.save(**({} if operation == "patch" else {"author": article.author}))

    assert "non_field_errors" in error.value.detail
    assert list(Article.objects.values_list("title", flat=True)) == ["Story"]
    assert article.tags.get().pk == 9


@pytest.mark.parametrize("removed", [False, True])
def test_save_rechecks_filtered_selection_on_writer(article, monkeypatch, removed):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    request = to_drf_serializer(Article)(article, data={"tags": [7]}, partial=True)
    request.fields["tags"].child_relation.queryset = Tag.objects.filter(name="Seven")
    request.is_valid(raise_exception=True)
    if removed:
        Tag.objects.filter(pk=7).delete()
    else:
        Tag.objects.filter(pk=7).update(name="No longer eligible")

    with pytest.raises(ValidationError) as error:
        request.save()

    assert "tags" in error.value.detail
    assert article.tags.get().pk == 9


@pytest.mark.parametrize("update_fields", [None, ["title"]])
def test_orm_save_checks_stored_links_despite_filtered_prefetch(
    article, monkeypatch, django_assert_num_queries, update_fields
):
    from django.db.models import Prefetch

    from nova.core.exceptions import NovaValidationError

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    row = Article.objects.prefetch_related(
        Prefetch("tags", queryset=Tag.objects.exclude(name="Nine"))
    ).get(pk=article.pk)
    row.title = "Draft"
    with django_assert_num_queries(0):
        # Standalone conversion retains its no-M2M-loading contract.
        assert row.to_pydantic().tags == []
    with pytest.raises(NovaValidationError):
        row.save(update_fields=update_fields)
    patch = to_drf_serializer(Article)(row, data={"title": "Draft"}, partial=True)
    assert not patch.is_valid()
    assert "non_field_errors" in patch.errors
    assert Article.objects.get(pk=row.pk).title == "Story"
    assert article.tags.get().pk == 9


def test_projected_orm_row_checks_stored_links_for_omitted_columns(article, monkeypatch):
    from nova.core.exceptions import NovaValidationError

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    new_author = Author.objects.create(name="Editor")
    Article.objects.filter(pk=article.pk).update(title="Draft")
    article.author = new_author
    with pytest.raises(NovaValidationError):
        article.save(update_fields=["author"])
    article.refresh_from_db()
    assert article.title == "Draft"
    assert article.author.name == "Writer"
    article.tags.clear()
    article.author = new_author
    article.save(update_fields=["author"])
    article.refresh_from_db()
    assert article.author == new_author
