"""
Component-based Admin UI definitions.
Generates JSON schemas for modern frontends (React/Vue/HTMX).
Replaces Django's monolithic template rendering.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, cast

from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    WrapSerializer,
)


class UIComponent(BaseModel):
    """Base class for all schema-driven UI nodes."""

    type: str
    props: dict[str, Any] = Field(default_factory=dict)
    events: dict[str, str] = Field(default_factory=dict)


class FormField(UIComponent):
    """Typed form input schema mapping directly to frontend primitives."""

    type: Literal["text", "number", "select", "date", "json"] = "text"  # type: ignore[reportIncompatibleVariableOverride]
    name: str
    label: str
    required: bool = True
    disabled: bool = False


class DataTable(UIComponent):
    """Data table schema for layout specification blocks."""

    type: Literal["datatable"] = "datatable"  # type: ignore[reportIncompatibleVariableOverride]
    columns: list[dict[str, str]] = Field(default_factory=lambda: cast("list[dict[str, str]]", []))
    source_url: str = ""
    searchable: bool = True
    paginated: bool = True


# A component mask uses field names. Nested list masks may also have integer keys.
_FieldMask = set[str] | dict[str, Any] | None

_LAYOUT_ADAPTERS = {cls: TypeAdapter(cls) for cls in (FormField, DataTable)}


# Leave the return schema inferred so that the exported JSON schema keeps UIComponent.
def _dump_component(
    node: UIComponent, handler: SerializerFunctionWrapHandler, info: SerializationInfo
):
    if info.serialize_as_any or not isinstance(node, (FormField, DataTable)):
        return handler(node)

    # Use only public component schemas. Duck typing could expose custom subclass state.
    schema = FormField if isinstance(node, FormField) else DataTable
    data = _LAYOUT_ADAPTERS[schema].dump_python(
        node,
        mode="json" if info.mode_is_json() else "python",
        include=cast(_FieldMask, info.include),
        exclude=cast(_FieldMask, info.exclude),
        by_alias=info.by_alias,
        exclude_unset=info.exclude_unset,
        exclude_defaults=info.exclude_defaults,
        exclude_none=info.exclude_none,
        round_trip=info.round_trip,
        context=info.context,
    )
    if type(node) is not schema:
        # A subclass can also opt out of serializing an inherited field.
        for name, field in type(node).model_fields.items():
            if field.exclude:
                data.pop(name, None)
    return data


class AdminPage(BaseModel):
    """Root configuration block for a unified administration dashboard screen."""

    title: str
    layout: list[Annotated[UIComponent, WrapSerializer(_dump_component)]]
