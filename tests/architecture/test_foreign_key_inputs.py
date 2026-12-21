"""The reverse conversion reads validated reference inputs independently of output rules."""

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.validation.serialization import model_to_dict, schema_input, schema_to_model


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


@isolate_apps()
def test_recursive_foreign_key_boundaries_for_models_and_input_mappings():
    class NodeInput(BaseModel):
        parent: "NodeInput | None"
        title: str = Field(validation_alias="label")
        file: str

    class Node(NovaModel):
        parent = models.ForeignKey("self", null=True, on_delete=models.SET_NULL)
        title = models.CharField(max_length=20)
        file = models.FileField()
        _nova_config = NovaConfig(pydantic_schema=NodeInput)

        class Meta:
            app_label = "reference_inputs"

    node = canonical = expected = None
    for index in range(32):
        title = str(index)
        path = f"docs/{index}.txt"
        node = Node(title=title, file=path, parent=node)
        canonical = {"title": title, "file": path, "parent": canonical}
        expected = {"label": title, "file": path, "parent": expected}

    assert node.to_dict() == canonical
    assert node.to_pydantic() == NodeInput.model_validate(expected)
    candidate = {"title": title, "file": path, "parent": node.parent}
    assert schema_input(NodeInput, candidate, model_cls=Node) == expected

    with pytest.raises(ValueError, match="Nested serialization exceeded 32 model levels"):
        Node(parent=node).to_dict()
    with pytest.raises(ValueError, match="Nested serialization exceeded 32 model levels"):
        schema_input(NodeInput, {"parent": node}, model_cls=Node)
    with pytest.raises(ValueError, match="Nested schema input exceeded 32 levels"):
        schema_input(NodeInput, {"parent": canonical}, model_cls=Node)


@pytest.mark.parametrize("by_alias", [True, False])
def test_nested_attribute_lookup_respects_disabled_and_missing_aliases(nested_models, by_alias):
    class Person(BaseModel):
        model_config = (
            ConfigDict() if by_alias else ConfigDict(validate_by_alias=False, validate_by_name=True)
        )

        display: str = Field(validation_alias="name")
        handle: str = Field(validation_alias="unavailable")
        optional: str | None = None

    class Article(BaseModel):
        owner: Person

    author, entry = nested_models
    entry._nova_config.pydantic_schema = Article
    person = author(name="Ada")
    person.display = "A. Lovelace"
    person.handle = "ada"
    dto = entry(owner=person).to_pydantic()
    assert dto.owner.display == ("Ada" if by_alias else "A. Lovelace")
    assert dto.owner.handle == "ada"
    assert "optional" not in dto.owner.model_fields_set


def test_validation_keeps_undeclared_inputs_for_the_schema_extra_policy():
    class Restricted(BaseModel):
        model_config = ConfigDict(extra="forbid")
        name: str = Field(validation_alias="by")

    payload = schema_input(Restricted, {"name": "Ada", "extra": {"key": 10}})
    assert payload == {"by": "Ada", "extra": {"key": 10}}
    with pytest.raises(ValidationError) as failure:
        Restricted.model_validate(payload)
    assert failure.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.django_db(transaction=True)
def test_dangling_reference_propagates_the_missing_object_error(nested_models):
    author, entry = nested_models
    with connection.schema_editor() as editor:
        editor.create_model(author)
    try:
        with pytest.raises(author.DoesNotExist):
            entry(owner_id=42).to_pydantic()
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(author)


def test_invalid_descriptor_result_identifies_the_relation(nested_models, monkeypatch):
    _, entry = nested_models
    row = entry(owner_id=42)
    monkeypatch.setattr(entry, "owner", property(lambda item: item.owner_id))
    with pytest.raises(TypeError, match=r"^Entry\.owner must resolve to a Django model\."):
        row.to_dict()


def test_reverse_conversion_keeps_a_resolved_django_instance(reference_models):
    class Resolved(BaseModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        owner: models.Model

    owner, record = reference_models
    person = owner(pk=42)
    row = record.from_pydantic(Resolved(owner=person))
    assert row.owner_id == 42
    assert row.owner is person


@pytest.mark.parametrize("value", [{"pk": 42}, [42]])
def test_reverse_conversion_rejects_nested_containers(reference_models, value):
    class Nested(BaseModel):
        owner: dict[str, int] | list[int]

    _, record = reference_models
    dto = Nested(owner=value)
    with pytest.raises(ValueError, match="Nested writes for owner require an explicit mapping"):
        schema_to_model(dto, model_cls=record)
    with pytest.raises(NovaValidationError):
        record.from_pydantic(dto)


def test_mixed_union_keeps_the_reference_scalar_without_fetching(reference_models):
    class Either(BaseModel):
        owner: int | HiddenReference

    _, record = reference_models
    record._nova_config.pydantic_schema = Either
    assert record(owner_id=42).to_pydantic() == Either(owner=42)


def test_nested_reference_projects_properties_declared_after_pk(nested_models, monkeypatch):
    class Person(BaseModel):
        pk: int
        badge: str

    class Article(BaseModel):
        owner: Person

    author, entry = nested_models
    monkeypatch.setattr(author, "badge", property(lambda obj: f"#{obj.pk}"), raising=False)
    entry._nova_config.pydantic_schema = Article
    row = entry(owner=author(pk=7))
    assert row.to_pydantic().owner == Person(pk=7, badge="#7")


@isolate_apps()
def test_abstract_self_reference_maps_aliases_at_each_depth():
    class NodeInput(BaseModel):
        title: str = Field(validation_alias="label")
        parent: "NodeInput | None"

    class AbstractNode(NovaModel):
        title = models.CharField(max_length=20)
        parent = models.ForeignKey("self", null=True, on_delete=models.SET_NULL)

        class Meta:
            abstract = True
            app_label = "reference_inputs"

    values = {"title": "A", "parent": {"title": "B", "parent": {"title": "C", "parent": None}}}
    payload = schema_input(NodeInput, values, model_cls=AbstractNode)
    assert NodeInput.model_validate(payload).parent.parent.title == "C"


def test_mixed_mapping_reference_preserves_pydantic_input(reference_models):
    class Identity(BaseModel):
        pk: int

    class Either(BaseModel):
        owner: int | Identity

    _, record = reference_models
    payload = schema_input(Either, {"owner": {"pk": 7}}, model_cls=record)
    assert Either.model_validate(payload).owner == Identity(pk=7)


@isolate_apps("tests")
def test_reverse_chain_respects_exclusions_and_the_same_depth_limit():
    class StepInput(BaseModel):
        title: str
        description: str | None = None
        extra: HiddenReference | None = None
        following: "StepInput | None"

    class Step(NovaModel):
        title = models.CharField(max_length=20)
        previous = models.OneToOneField(
            "self", null=True, on_delete=models.SET_NULL, related_name="following"
        )
        _nova_config = NovaConfig(pydantic_schema=StepInput)

        class Meta:
            app_label = "tests"

    first = last = Step(title="0")
    for index in range(1, 32):
        last = Step(previous=last, title=str(index))
    assert model_to_dict(first, schema_cls=StepInput, exclude={"following"}) == {"title": "0"}
    dto = first.to_pydantic()
    for index in range(32):
        assert dto.title == str(index)
        dto = dto.following
    assert dto is None

    Step(previous=last, title="32")
    with pytest.raises(ValueError, match="Nested serialization exceeded"):
        first.to_dict()
