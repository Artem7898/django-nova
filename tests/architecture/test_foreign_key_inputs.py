"""The reverse conversion reads validated reference inputs independently of output rules."""

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, ConfigDict, Field, field_serializer

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError


class HiddenReference(BaseModel):
    owner: int | None = Field(default=None, exclude=True)


class AliasedReference(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)
    owner: int | None = Field(default=None, validation_alias="key", serialization_alias="ownerKey")


class MaskedReference(BaseModel):
    owner: int | None = None

    @field_serializer("owner")
    def mask_owner(self, value):
        return None


@pytest.fixture
def reference_models():
    with isolate_apps():

        class Owner(NovaModel):
            class Meta:
                app_label = "reference_inputs"

        class Record(NovaModel):
            owner = models.ForeignKey(
                Owner, null=True, blank=True, default=7, on_delete=models.SET_NULL
            )
            _nova_config = NovaConfig(pydantic_schema=HiddenReference)

            class Meta:
                app_label = "reference_inputs"

        yield Owner, Record


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("schema", [HiddenReference, AliasedReference, MaskedReference])
def test_reference_output_rules_do_not_change_persisted_key(
    reference_models, schema, django_assert_num_queries
):
    owner, record = reference_models
    record._nova_config.pydantic_schema = schema
    with connection.schema_editor() as editor:
        editor.create_model(owner)
        editor.create_model(record)
    try:
        owner.objects.create(pk=42)
        with django_assert_num_queries(0):
            dto = record(owner_id=42).to_pydantic()
            assert dto.owner == 42
            assert dto.model_dump(by_alias=True).get("owner") is None
            restored = record.from_pydantic(dto)
        assert restored.owner_id == 42
        restored.save()
        restored.refresh_from_db()
        assert restored.owner_id == 42
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(record)
            editor.delete_model(owner)


@pytest.mark.parametrize("schema", [HiddenReference, AliasedReference, MaskedReference])
def test_reference_absent_uses_django_default_and_explicit_null_clears(reference_models, schema):
    _, record = reference_models
    field = "key" if schema is AliasedReference else "owner"
    assert record.from_pydantic(schema.model_validate({})).owner_id == 7
    assert record.from_pydantic(schema.model_validate({field: None})).owner_id is None


def test_undeclared_extras_and_nested_values_cannot_supply_a_reference(reference_models):
    class Extra(BaseModel):
        model_config = ConfigDict(extra="allow")

    class Nested(BaseModel):
        owner: HiddenReference = Field(exclude=True)

    _, record = reference_models
    assert record.from_pydantic(Extra(owner=42)).owner_id == 7
    with pytest.raises(NovaValidationError):
        record.from_pydantic(Nested(owner=HiddenReference(owner=42)))


@pytest.fixture
def nested_models():
    class Person(BaseModel):
        name: str

    class EntrySchema(BaseModel):
        owner: Person
        reviewer: Person | None

    with isolate_apps():

        class Author(NovaModel):
            name = models.CharField(max_length=60)

            class Meta:
                app_label = "reference_inputs"

        class Entry(NovaModel):
            owner = models.ForeignKey(Author, on_delete=models.CASCADE)
            reviewer = models.ForeignKey(
                Author, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
            )
            _nova_config = NovaConfig(pydantic_schema=EntrySchema)

            class Meta:
                app_label = "reference_inputs"

        yield Author, Entry


@pytest.mark.parametrize("operation", ["to_pydantic", "save"])
def test_absent_required_nested_reference_is_a_validation_error(nested_models, operation):
    _, entry = nested_models
    item = entry()
    with pytest.raises(NovaValidationError) as error:
        getattr(item, operation)()
    assert "owner" in error.value.details


def test_nested_reference_preserves_an_assigned_unsaved_object(nested_models):
    author, entry = nested_models
    item = entry(owner=author(name="Ada"))
    assert item.owner_id is None
    assert item.to_dict() == {"owner": {"name": "Ada"}, "reviewer": None}
    assert item.to_pydantic().owner.name == "Ada"


@pytest.mark.django_db
def test_nested_reference_propagates_a_database_failure(nested_models):
    # No table exists for this isolated model.
    from django.db import DatabaseError

    _, entry = nested_models
    with pytest.raises(DatabaseError):
        entry(owner_id=42).to_pydantic()


@pytest.mark.django_db(transaction=True)
async def test_nested_reference_propagates_async_access_failure(nested_models):
    from django.core.exceptions import SynchronousOnlyOperation

    _, entry = nested_models
    with pytest.raises(SynchronousOnlyOperation):
        entry(owner_id=42).to_pydantic()


def test_nested_aliases_validate_at_each_level_without_changing_to_dict(nested_models):
    class AuthorInput(BaseModel):
        name: str = Field(validation_alias="by", min_length=2)

    class EntryInput(BaseModel):
        owner: AuthorInput | None = Field(validation_alias="author")

    class ShelfInput(BaseModel):
        article: EntryInput = Field(validation_alias="entry")

    author, entry = nested_models
    with isolate_apps():

        class Shelf(NovaModel):
            article = models.ForeignKey(entry, on_delete=models.CASCADE)
            _nova_config = NovaConfig(pydantic_schema=ShelfInput)

            class Meta:
                app_label = "reference_inputs"

        item = Shelf(article=entry(owner=author(name="Ada")))
        original = {"article": {"owner": {"name": "Ada"}}}
        assert item.to_dict() == original
        assert item.to_pydantic().article.owner.name == "Ada"
        assert item.to_dict() == original
        item.article.owner.name = "A"
        with pytest.raises(NovaValidationError):
            item.to_pydantic()


def test_nested_pk_alias_cannot_read_a_different_attribute(nested_models):
    class AliasedPerson(BaseModel):
        pk: int = Field(validation_alias="name")

    class Article(BaseModel):
        owner: AliasedPerson

    author, entry = nested_models
    entry._nova_config.pydantic_schema = Article
    row = entry(owner=author(pk=42, name="7"))
    assert row.to_pydantic().owner.pk == 42
