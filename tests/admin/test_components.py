"""Public schemas for admin pages and their child components."""

import json

import pytest
from pydantic import BaseModel, Field, Json, ValidationError, field_serializer

from nova.admin.components import AdminPage, DataTable, FormField, UIComponent


def test_component_defaults_belong_to_one_table():
    first = DataTable()
    second = DataTable()

    first.props["caption"] = "Orders"
    first.events["select"] = "edit"
    first.columns.append({"key": "name"})

    assert second.props == second.events == {}
    assert second.columns == []
    assert second.type == "datatable"
    assert second.source_url == ""
    assert second.searchable and second.paginated


@pytest.mark.parametrize("kind", ["text", "number", "select", "date", "json"])
def test_form_field_types_and_flags(kind):
    field = FormField(name="value", label="Value", type=kind, required=False, disabled=True)

    assert field.type == kind
    assert not field.required and field.disabled


def test_page_accepts_empty_layout_and_preserves_custom_nodes():
    page = AdminPage(title="Orders", layout=[])
    page.layout.append(UIComponent(type="banner", props={"count": 2}, events={"click": "open"}))

    assert AdminPage.model_validate_json(page.model_dump_json()) == page


@pytest.mark.parametrize(
    ("model", "data", "location", "code"),
    [
        (
            UIComponent,
            {"type": "button", "events": {"click": 5}},
            ("events", "click"),
            "string_type",
        ),
        (FormField, {"label": "Title"}, ("name",), "missing"),
        (FormField, {"name": "x", "label": "X", "type": "file"}, ("type",), "literal_error"),
        (DataTable, {"type": "select"}, ("type",), "literal_error"),
        (DataTable, {"columns": [{"key": 1}]}, ("columns", 0, "key"), "string_type"),
        (AdminPage, {"title": "Orders", "layout": [{}]}, ("layout", 0, "type"), "missing"),
    ],
)
def test_component_errors_identify_the_invalid_input(model, data, location, code):
    with pytest.raises(ValidationError) as exc:
        model.model_validate(data)

    assert [(e["loc"], e["type"]) for e in exc.value.errors()] == [(location, code)]


def test_page_json_retains_typed_component_settings():
    field = FormField(name="title", label="Title")
    assert field.required is True and field.disabled is False
    table = DataTable(columns=[{"key": "title"}], source_url="/orders/")
    page = AdminPage(title="Orders", layout=[field, table])

    assert json.loads(page.model_dump_json())["layout"] == [
        field.model_dump(mode="json"),
        table.model_dump(mode="json"),
    ]

    assert page.model_dump()["layout"] == [field.model_dump(), table.model_dump()]


def test_page_respects_nested_exclusions_and_limits_custom_fields():
    class InternalField(FormField):
        internal_id: int

    class Banner(UIComponent):
        editor: str

    page = AdminPage(
        title="Orders",
        layout=[
            InternalField(name="order", label="Order", internal_id=42),
            Banner(type="banner", props={"color": "blue"}, editor="alice"),
        ],
    )
    layout = json.loads(page.model_dump_json(exclude={"layout": {0: {"label"}}}))["layout"]

    assert layout == [
        FormField(name="order", label="Order").model_dump(exclude={"label"}),
        UIComponent(type="banner", props={"color": "blue"}).model_dump(),
    ]


@pytest.mark.parametrize("kind", ["text", "datatable", "custom"])
def test_generic_layout_nodes_do_not_gain_subclass_defaults(kind):
    node = UIComponent(type=kind)
    page = AdminPage.model_validate({"title": "Preview", "layout": [{"type": kind}]})
    assert page.model_dump()["layout"] == [node.model_dump()]


def test_page_export_preserves_sparse_nested_selection():
    table = DataTable(columns=[{"key": "id", "title": "Number"}], paginated=False)
    page = AdminPage(title="Orders", layout=[table])
    assert page.model_dump(exclude_unset=True)["layout"] == [table.model_dump(exclude_unset=True)]
    assert page.model_dump(include={"layout": {0: {"columns": {0: {"title"}}}}}) == {
        "layout": [{"columns": [{"title": "Number"}]}]
    }


def test_public_layout_honors_excluded_fields_and_explicit_duck_typing():
    class InternalTable(DataTable):
        source_url: str = Field(default="/internal", exclude=True)
        editor: str = "owner"

    table = InternalTable(columns=[{"key": "title"}])
    page = AdminPage(title="Orders", layout=[table])

    public = table.model_dump(exclude={"editor"})
    assert page.model_dump()["layout"] == [public]
    assert page.model_dump(exclude_unset=True)["layout"] == [{"columns": [{"key": "title"}]}]
    assert json.loads(page.model_dump_json(serialize_as_any=True))["layout"] == [table.model_dump()]


def test_page_exports_a_structured_component_schema():
    schema = AdminPage.model_json_schema(mode="serialization")
    assert schema["properties"]["layout"]["items"] == {"$ref": "#/$defs/UIComponent"}
    assert schema["$defs"]["UIComponent"]["required"] == ["type"]


def test_page_forwards_serialization_options_to_nested_props():
    class Caption(BaseModel):
        text: str = Field(serialization_alias="title")
        subtitle: str | None
        options: Json[list[int]]

        @field_serializer("text")
        def localize(self, text, info):
            return (info.context["locale"], info.mode, text)

    caption = Caption(text="Orders", subtitle=None, options="[1, 2]")
    field = FormField(name="order", label="Order", props={"caption": caption})
    page = AdminPage(title="Preview", layout=[field])

    for mode in ("python", "json"):
        settings = {
            "mode": mode,
            "by_alias": True,
            "exclude_defaults": True,
            "exclude_none": True,
            "round_trip": True,
            "context": {"locale": "en"},
        }
        expected = field.model_dump(**settings)
        assert page.model_dump(**settings)["layout"] == [expected]
