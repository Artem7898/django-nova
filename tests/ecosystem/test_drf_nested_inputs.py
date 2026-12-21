"""Model and DRF validation must agree about the same nested foreign key."""

import traceback
from typing import Literal

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import OperationalError, models
from pydantic import BaseModel, Field, ValidationError
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem.drf import to_drf_serializer


class AllowedOwner(BaseModel):
    name: str = Field(validation_alias="by")
    pk: Literal[7] | None = None


class RestrictedInput(BaseModel):
    title: str
    owner: AllowedOwner


class GuardedOwner(NovaModel):
    name = models.CharField(max_length=40)

    class Meta:
        app_label = "tests"


class GuardedRecord(NovaModel):
    title = models.CharField(max_length=40)
    owner = models.ForeignKey(GuardedOwner, on_delete=models.CASCADE)
    _nova_config = NovaConfig(pydantic_schema=RestrictedInput, strict_validation=True)

    class Meta:
        app_label = "tests"


pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("key", [7, 42])
def test_nested_validation_uses_the_real_pk_without_changing_to_dict(
    key, django_assert_num_queries
):
    owner = GuardedOwner.objects.create(pk=key, name="Ada")
    row = GuardedRecord(title="Draft", owner=owner)
    payload = {"title": "Draft", "owner": {"by": "Ada", "pk": key}}
    with django_assert_num_queries(0):
        assert row.to_dict() == {"title": "Draft", "owner": {"name": "Ada"}}
        if key == 7:
            assert row.to_pydantic() == RestrictedInput.model_validate(payload)
        else:
            with pytest.raises(ValidationError):
                RestrictedInput.model_validate(payload)
            with pytest.raises(NovaValidationError) as failure:
                row.to_pydantic()
            assert failure.value.details == {"owner": "literal_error"}


@pytest.mark.parametrize("key", [7, 42])
def test_strict_save_checks_an_unloaded_nested_reference(key):
    GuardedOwner.objects.create(pk=key, name="Ada")
    row = GuardedRecord(title="Draft", owner_id=key)
    if key == 7:
        row.save()
        assert GuardedRecord.objects.get().owner_id == key
    else:
        with pytest.raises(NovaValidationError) as failure:
            row.save()
        assert failure.value.details == {"owner": "literal_error"}
        assert not GuardedRecord.objects.exists()


@pytest.mark.parametrize("key", [7, 42])
@pytest.mark.parametrize("action", ["post", "patch", "patch-omitted"])
def test_nested_reference_uses_one_lookup_for_the_candidate(key, action, django_assert_num_queries):
    owner = GuardedOwner.objects.create(pk=key, name="Ada")
    serializer = to_drf_serializer(GuardedRecord)
    data = {"title": "New"}
    if action != "patch-omitted":
        data["owner"] = key
    if action == "post":
        request = serializer(data=data)
    else:
        # Simulate a row written before the restriction existed.
        GuardedRecord.objects.bulk_create([GuardedRecord(title="Old", owner=owner)])
        request = serializer(GuardedRecord.objects.get(), data=data, partial=True)

    with django_assert_num_queries(1):
        valid = request.is_valid()
    if key == 7:
        assert valid, request.errors
        assert ("owner" in request.validated_data) == ("owner" in data)
        request.save()
        assert GuardedRecord.objects.values_list("title", "owner_id").get() == ("New", key)
    else:
        assert not valid
        assert request.errors["owner"][0].code == "literal_error"
        expected = [] if action == "post" else [("Old", key)]
        assert list(GuardedRecord.objects.values_list("title", "owner_id")) == expected


class OwnerKey(BaseModel):
    pk: int


class MixedScalarInput(BaseModel):
    title: str
    owner: int | AllowedOwner


class LimitedScalarInput(BaseModel):
    title: str
    owner: Literal[7] | OwnerKey


@pytest.mark.parametrize("schema", [MixedScalarInput, LimitedScalarInput])
@pytest.mark.parametrize("action", ["post", "patch", "patch-omitted"])
def test_mixed_reference_uses_the_same_scalar_branch_as_the_orm(
    schema, action, monkeypatch, django_assert_num_queries
):
    monkeypatch.setattr(GuardedRecord._nova_config, "pydantic_schema", schema)
    owner = GuardedOwner.objects.create(pk=42, name="Ada")
    row = GuardedRecord(title="Old", owner=owner)
    data = {"title": "New"}
    if action != "patch-omitted":
        data["owner"] = owner.pk
    current = None
    if action != "post":
        GuardedRecord.objects.bulk_create([row])
        current = GuardedRecord.objects.get()

    request = to_drf_serializer(GuardedRecord)(current, data=data, partial=current is not None)
    with django_assert_num_queries(0 if action == "patch-omitted" else 1):
        valid = request.is_valid()
    if schema is MixedScalarInput:
        assert row.to_pydantic().owner == 42
        assert valid, request.errors
        if "owner" in data:
            assert request.validated_data["owner"] == owner
        request.save()
        assert GuardedRecord.objects.values_list("title", "owner_id").get() == ("New", 42)
    else:
        with pytest.raises(NovaValidationError):
            row.to_pydantic()
        assert not valid
        assert "owner" in request.errors
        expected = [] if action == "post" else [("Old", 42)]
        assert list(GuardedRecord.objects.values_list("title", "owner_id")) == expected


class CheckedOwner(BaseModel):
    checked: bool


class CheckedInput(BaseModel):
    title: str
    owner: CheckedOwner


@pytest.fixture
def property_view(monkeypatch):
    monkeypatch.setattr(GuardedRecord._nova_config, "pydantic_schema", CheckedInput)

    class RecordView(ModelViewSet):
        queryset = GuardedRecord.objects.all()
        serializer_class = to_drf_serializer(GuardedRecord)

    return RecordView.as_view({"post": "create", "patch": "partial_update"})


@pytest.mark.parametrize("problem", [ValueError, DjangoValidationError, DRFValidationError])
@pytest.mark.parametrize("action", ["post", "patch", "patch-omitted"])
def test_nested_property_rejection_never_echoes_stored_data(
    monkeypatch, property_view, problem, action
):
    @property
    def checked(owner):
        raise problem(f"Rejected {owner.name}")

    monkeypatch.setattr(GuardedOwner, "checked", checked, raising=False)
    marker = "PRIVATE_VALUE_FROM_DATABASE"
    owner = GuardedOwner.objects.create(name=marker)
    factory = APIRequestFactory()
    data = {"title": "New"}
    if action != "patch-omitted":
        data["owner"] = owner.pk
    if action == "post":
        response = property_view(factory.post("/", data, format="json"))
        assert not GuardedRecord.objects.exists()
    else:
        current = GuardedOwner.objects.create(name="Old") if action == "patch" else owner
        row = GuardedRecord(title="Old", owner=current)
        GuardedRecord.objects.bulk_create([row])
        response = property_view(factory.patch("/", data, format="json"), pk=row.pk)
        row.refresh_from_db()
        assert (row.title, row.owner_id) == ("Old", current.pk)

    assert response.status_code == 400
    assert marker.encode() not in response.render().content
    assert response.data == {"non_field_errors": ["Invalid value (value_error)."]}
    assert response.data["non_field_errors"][0].code == "value_error"


def test_nested_property_database_failure_propagates(monkeypatch, property_view):
    @property
    def checked(owner):
        raise OperationalError("Database unavailable")

    monkeypatch.setattr(GuardedOwner, "checked", checked, raising=False)
    owner = GuardedOwner.objects.create(name="Ada")
    request = APIRequestFactory().post("/", {"title": "New", "owner": owner.pk}, format="json")
    with pytest.raises(OperationalError, match="Database unavailable"):
        property_view(request)
    assert not GuardedRecord.objects.exists()


@pytest.mark.parametrize("operation", ["to_pydantic", "save"])
@pytest.mark.parametrize("problem", [ValueError, DjangoValidationError, DRFValidationError])
def test_orm_nested_property_errors_detach_stored_values(monkeypatch, problem, operation):
    @property
    def checked(owner):
        raise problem(f"Rejected {owner.name}")

    monkeypatch.setattr(GuardedRecord._nova_config, "pydantic_schema", CheckedInput)
    monkeypatch.setattr(GuardedOwner, "checked", checked, raising=False)
    marker = "PRIVATE_VALUE_FROM_DATABASE"
    owner = GuardedOwner.objects.create(name=marker)
    row = GuardedRecord(title="Draft", owner_id=owner.pk)

    with pytest.raises(NovaValidationError, match="Failed to convert") as caught:
        getattr(row, operation)()
    error = caught.value
    assert error.__context__ is error.__cause__ is None
    assert marker not in repr((error.args, error.details, vars(error)))
    assert marker not in "".join(traceback.format_exception(error))
    assert not GuardedRecord.objects.exists()


@pytest.mark.parametrize("operation", ["to_pydantic", "save"])
@pytest.mark.parametrize("problem", [OperationalError, RuntimeError, PermissionDenied])
def test_orm_nested_property_non_validation_errors_propagate(monkeypatch, operation, problem):
    original = problem("Unavailable")

    @property
    def checked(owner):
        raise original

    monkeypatch.setattr(GuardedRecord._nova_config, "pydantic_schema", CheckedInput)
    monkeypatch.setattr(GuardedOwner, "checked", checked, raising=False)
    owner = GuardedOwner.objects.create(name="Ada")
    row = GuardedRecord(title="Draft", owner_id=owner.pk)

    with pytest.raises(problem) as caught:
        getattr(row, operation)()
    assert caught.value is original
    assert not GuardedRecord.objects.exists()


class ProfileData(BaseModel):
    name: str = Field(validation_alias="display")
    pk: int


class HolderData(BaseModel):
    title: str
    bio: ProfileData


class ProfileHolder(NovaModel):
    title = models.CharField(max_length=30)
    code = models.CharField(max_length=20, unique=True)
    _nova_config = NovaConfig(pydantic_schema=HolderData)

    class Meta:
        app_label = "tests"


class HolderProfile(NovaModel):
    person = models.OneToOneField(
        ProfileHolder, related_name="bio", related_query_name="profile", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=30)

    class Meta:
        app_label = "tests"


class NamedProfile(NovaModel):
    person = models.OneToOneField(
        ProfileHolder, to_field="code", related_name="by_code", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=30)

    class Meta:
        app_label = "tests"


class InviteData(BaseModel):
    guest: HolderData


class ProfileInvite(NovaModel):
    guest = models.ForeignKey(ProfileHolder, on_delete=models.CASCADE)
    _nova_config = NovaConfig(pydantic_schema=InviteData)

    class Meta:
        app_label = "tests"


@pytest.fixture
def holders():
    return ProfileHolder.objects.bulk_create(
        [ProfileHolder(title="Before", code="first"), ProfileHolder(title="Other", code="second")]
    )


@pytest.mark.parametrize("action", ["dto", "update", "insert", "patch"])
def test_moved_reverse_profile_is_not_valid_for_previous_holder(
    holders, action, django_assert_num_queries
):
    first, second = holders
    profile = HolderProfile.objects.create(person=first, name="Ada")
    assert first.to_pydantic().bio.pk == profile.pk
    profile.person = second
    profile.save()
    assert first.bio.person_id == second.pk
    with django_assert_num_queries(0):
        assert second.to_pydantic().bio.name == "Ada"
        if action == "patch":
            request = to_drf_serializer(ProfileHolder)(first, data={"title": "After"}, partial=True)
            with pytest.raises(DRFValidationError):
                request.is_valid(raise_exception=True)
            assert "non_field_errors" in request.errors
        else:
            with pytest.raises(NovaValidationError):
                if action == "dto":
                    first.to_pydantic()
                elif action == "update":
                    first.title = "After"
                    first.save()
                else:
                    ProfileInvite(guest=first).save()

    assert not ProfileInvite.objects.exists()
    stored = ProfileHolder.objects.get(pk=first.pk)
    assert stored.title == "Before"
    with pytest.raises(NovaValidationError):
        stored.to_pydantic()
    assert ProfileHolder.objects.get(pk=second.pk).to_pydantic().bio.pk == profile.pk
    invite = ProfileInvite.objects.create(guest=second)
    assert ProfileInvite.objects.get(pk=invite.pk).to_pydantic().guest.bio.name == "Ada"


def test_moved_reverse_profile_checks_to_field_even_after_direct_key_change(
    holders, monkeypatch, django_assert_num_queries
):
    class NamedHolder(BaseModel):
        by_code: ProfileData | None

    monkeypatch.setattr(ProfileHolder._nova_config, "pydantic_schema", NamedHolder)
    first, second = holders
    profile = NamedProfile.objects.create(person=first, name="Ada")
    assert first.to_pydantic().by_code.pk == profile.pk
    profile.person_id = second.code
    profile.save()
    with django_assert_num_queries(0), pytest.raises(NovaValidationError):
        first.to_pydantic()
    first.refresh_from_db()
    assert first.to_pydantic().by_code is None
    assert second.to_pydantic().by_code.name == "Ada"


@pytest.mark.parametrize("mode", ["auto", "deferred"])
@pytest.mark.parametrize("move", ["person", "person_id"])
def test_joined_reverse_profile_with_deferred_target(
    holders, monkeypatch, django_assert_num_queries, mode, move
):
    class NamedHolder(BaseModel):
        title: str
        by_code: ProfileData

    monkeypatch.setattr(ProfileHolder._nova_config, "pydantic_schema", NamedHolder)
    first, second = holders
    NamedProfile.objects.create(person=first, name="Ada")
    qs = ProfileHolder.objects.filter(pk=first.pk)
    qs = qs.auto() if mode == "auto" else qs.select_related("by_code").defer("code")
    with django_assert_num_queries(1):
        row = qs.get()
        assert row.to_pydantic().by_code.name == "Ada"

    profile = row.by_code
    if move == "person":
        profile.person = second
    else:
        profile.person_id = second.code
    profile.save()
    with django_assert_num_queries(0), pytest.raises(NovaValidationError):
        row.to_pydantic()
    assert second.to_pydantic().by_code.name == "Ada"


@pytest.mark.parametrize("method", ["only", "defer"])
def test_auto_retains_reverse_join_keys_when_owner_code_changes(
    holders, monkeypatch, django_assert_num_queries, method
):
    class NamedHolder(BaseModel):
        title: str
        by_code: ProfileData

    monkeypatch.setattr(ProfileHolder._nova_config, "pydantic_schema", NamedHolder)
    first, _ = holders
    NamedProfile.objects.create(person=first, name="Ada")
    qs = ProfileHolder.objects.filter(pk=first.pk)
    qs = qs.only("title", "by_code__name") if method == "only" else qs.defer("by_code__person_id")
    with django_assert_num_queries(1):
        row = qs.auto().get()
        assert row.to_pydantic().by_code.name == "Ada"
    row.code = "changed"
    with django_assert_num_queries(0), pytest.raises(NovaValidationError):
        row.to_pydantic()
