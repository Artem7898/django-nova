"""Both Pydantic errors and arbitrary validator failures can contain private data."""

import pytest
from pydantic import BaseModel, field_validator

from nova.admin.api import compile_admin
from tests.models import Author


@pytest.mark.django_db
@pytest.mark.parametrize(("failure", "location"), [(RuntimeError, "__all__"), (ValueError, "name")])
def test_admin_does_not_expose_validator_details(monkeypatch, failure, location):
    marker = "private-backend-details"

    class NameCheck(BaseModel):
        name: str

        @field_validator("name")
        @classmethod
        def check_name(cls, value):
            raise failure(marker)

    monkeypatch.setattr(Author._nova_config, "pydantic_schema", NameCheck)
    form = compile_admin(Author).form({"name": "ordinary"})

    assert not form.is_valid()
    assert set(form.errors) == {location}
    assert marker not in form.errors.as_json()
    assert marker not in form.as_p()
    assert not Author.objects.exists()
