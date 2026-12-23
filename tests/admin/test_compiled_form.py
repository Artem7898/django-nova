"""Validation of real ModelForms returned by the admin compiler."""

import pytest
from pydantic import BaseModel, Field

from nova.admin.api import compile_admin
from tests.models import Author


class DisplayName(BaseModel):
    name: str = Field(alias="displayName", min_length=3)


@pytest.mark.django_db
def test_admin_accepts_input_alias_and_saves_the_model_name(monkeypatch):
    monkeypatch.setattr(Author._nova_config, "pydantic_schema", DisplayName)
    form = compile_admin(Author).form({"name": "Valid"})
    assert form.is_valid(), form.errors
    assert Author.objects.get(pk=form.save().pk).name == "Valid"


@pytest.mark.django_db
def test_admin_maps_alias_errors_to_visible_fields(monkeypatch):
    monkeypatch.setattr(Author._nova_config, "pydantic_schema", DisplayName)
    form = compile_admin(Author).form({"name": "A"})
    assert not form.is_valid()
    assert set(form.errors) == {"name"}


@pytest.mark.django_db
def test_unmapped_schema_location_is_a_non_field_error(monkeypatch):
    class ExtraInput(BaseModel):
        name: str
        missing: str

    monkeypatch.setattr(Author._nova_config, "pydantic_schema", ExtraInput)
    form = compile_admin(Author).form({"name": "Valid"})
    assert not form.is_valid()
    assert form.non_field_errors()
