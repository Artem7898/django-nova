"""Check standalone field descriptions against the active compiler and schema bridge."""

from dataclasses import FrozenInstanceError

import pytest
from django.db import models
from django.test.utils import isolate_apps
from pydantic import ValidationError

from nova import NovaModel
from nova.validation.field_compiler import compile_field
from nova.validation.field_contract import NovaFieldContract
from nova.validation.pydantic_bridge import generate_pydantic_schema


def test_nullable_relation_can_still_require_input():
    field = NovaFieldContract("author", "author_id", int, nullable=True, relation=True)

    assert field.required and not field.optional
    assert field.attname == "author_id"
    with pytest.raises(FrozenInstanceError):
        field.required = False


@isolate_apps()
def test_compiled_schema_agrees_with_the_scalar_field_descriptions():
    class Article(NovaModel):
        title = models.CharField(max_length=3)
        views = models.IntegerField(default=0)

        class Meta:
            app_label = "field_contracts"

    # The compiler returns its own FieldContract. These are independent expectations.
    title = NovaFieldContract("title", "title", str, max_length=3)
    views = NovaFieldContract("views", "views", int, required=False, has_default=True)
    schema = generate_pydantic_schema(Article)

    for expected in (title, views):
        django_field = Article._meta.get_field(expected.name)
        compiled = compile_field(django_field)
        info = schema.model_fields[expected.name]

        assert django_field.attname == expected.attname
        assert info.annotation is compiled.python_type is expected.python_type
        assert info.is_required() == compiled.required == (not expected.optional)
        assert compiled.has_default == expected.has_default
        assert compiled.max_length == expected.max_length

    value = schema.model_validate({"title": "abc"})
    assert value.views == 0
    with pytest.raises(ValidationError) as exc:
        schema.model_validate({"title": "abcd"})
    assert exc.value.errors()[0]["type"] == "string_too_long"
