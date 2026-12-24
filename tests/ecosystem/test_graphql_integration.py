"""Run Strawberry queries against the projected Pydantic types."""

from decimal import Decimal

import pytest
from pydantic import BaseModel, create_model

from nova.ecosystem import to_strawberry_type
from tests.models import AuthorSchema, Lab, NodeSchema

strawberry = pytest.importorskip("strawberry")


class Reading(BaseModel):
    samples: tuple[int, ...]
    approved: bool | None


@pytest.mark.asyncio
async def test_graphql_async_query_preserves_collections_and_nullable_values():
    projection = to_strawberry_type(schema=Reading)

    @strawberry.type
    class Query:
        @strawberry.field
        async def readings(self) -> list[projection]:
            return [
                projection(samples=[], approved=None),
                projection(samples=[2, 3], approved=False),
            ]

    schema = strawberry.Schema(query=Query)
    result = await schema.execute("{ readings { samples approved } }")
    assert not result.errors
    assert result.data == {
        "readings": [{"samples": [], "approved": None}, {"samples": [2, 3], "approved": False}]
    }


def test_graphql_recursive_type_can_resolve_and_validate_queries():
    node = to_strawberry_type(schema=NodeSchema)
    schema = strawberry.Schema(query=node)
    root = node(name="child", parent=node(name="root", parent=None))
    result = schema.execute_sync("{ name parent { name parent { name } } }", root_value=root)
    assert not result.errors
    assert result.data == {"name": "child", "parent": {"name": "root", "parent": None}}

    invalid = schema.execute_sync("{ unknown }", root_value=root)
    assert invalid.data is None
    assert invalid.errors and "unknown" in invalid.errors[0].message


@pytest.mark.parametrize(
    ("annotation", "reason"),
    [
        (str | int, "multi-type unions"),
        (tuple[int, str], "fixed-length tuples"),
        (list[()], "exactly one element type"),
        (Decimal, "Unsupported Pydantic annotation"),
    ],
)
def test_graphql_invalid_annotations_fail_at_compilation(annotation, reason):
    schema = create_model("InvalidSchema", value=(annotation, ...))
    with pytest.raises(TypeError, match=reason):
        to_strawberry_type(schema=schema)


def test_graphql_rejects_invalid_nested_fields_before_building_a_query():
    class Price(BaseModel):
        amount: Decimal

    class Quote(BaseModel):
        price: Price

    with pytest.raises(TypeError, match="Unsupported Pydantic annotation"):
        to_strawberry_type(schema=Quote)


def test_graphql_requires_model_configuration():
    with pytest.raises(ValueError, match="object requires _nova_config"):
        to_strawberry_type(model_cls=object)


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="The GraphQL compiler accepts two conflicting schema sources and discards the model.",
)
def test_graphql_rejects_conflicting_schema_sources():
    with pytest.raises(ValueError):
        to_strawberry_type(model_cls=Lab, schema=AuthorSchema)
