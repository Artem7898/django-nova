"""Public schemas for admin pages and their child components."""

import json

import pytest
from pydantic import ValidationError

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


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="AdminPage serializes layout as UIComponent and drops field and table settings",
)
def test_page_json_retains_typed_component_settings():
    field = FormField(name="title", label="Title")
    table = DataTable(columns=[{"key": "title"}], source_url="/orders/")
    page = AdminPage(title="Orders", layout=[field, table])

    assert json.loads(page.model_dump_json())["layout"] == [
        field.model_dump(mode="json"),
        table.model_dump(mode="json"),
    ]
