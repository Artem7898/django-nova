"""Document JSON, typed domain service and real HTTP DRF share one invoice oracle."""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from django.urls import path

pytest.importorskip("rest_framework", reason="Cross-adapter contracts require the drf extra")

from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.views import APIView
from tests.patch_contracts.cross_adapter_support import (
    FIELDS,
    POLICY_VERSION,
    SCHEMA_VERSION,
    VALIDATION_ERRORS,
    CommandRejectedError,
    DocumentError,
    InvoiceCommand,
    InvoiceService,
    Issue,
    Source,
    command_from_values,
    issues_from_validation,
    normalize_values,
    parse_document,
)

from nova.ecosystem import to_drf_serializer

CASES = json.loads(Path(__file__).with_name("invoice_commands.json").read_text())
ADAPTERS = ("document", "domain", "drf")


def document(operation, invoice_id, values):
    return json.dumps(
        {
            "format": "nova-invoice-document-v1",
            "document_id": "fictional-invoice-001",
            "row": 7,
            "operation": operation,
            "invoice_id": invoice_id,
            "values": values,
        }
    )


def stored_rows(domain):
    return list(domain.model.objects.order_by("pk").values())


def typed_values(values):
    # Expected values come from the scenario file, never the production normalizer.
    return {key: Decimal(value) if key == "amount" else value for key, value in values.items()}


@pytest.fixture
def command_app(invoice_domain, settings):
    domain = invoice_domain
    service = InvoiceService(domain)
    serializer_cls = to_drf_serializer(domain.model)
    http_commands, http_write_sets = [], []

    class InvoiceView(APIView):
        authentication_classes = []
        permission_classes = []
        parser_classes = [JSONParser]

        def execute(self, request, operation, invoice_id):
            try:
                command = command_from_values(operation, invoice_id, request.data)
                http_commands.append(command)
                instance = (
                    domain.model.objects.get(pk=invoice_id) if operation == "update" else None
                )
                serializer = serializer_cls(
                    instance, data=command.values(), partial=operation == "update"
                )
                serializer.is_valid(raise_exception=True)
                http_write_sets.append(frozenset(serializer.validated_data))
                instance = serializer.save()
            except VALIDATION_ERRORS as exc:
                return Response(
                    {
                        "issues": [
                            [issue.code, list(issue.path)] for issue in issues_from_validation(exc)
                        ]
                    },
                    status=400,
                )
            return Response({"id": instance.pk}, status=201 if operation == "create" else 200)

        def post(self, request):
            return self.execute(request, "create", None)

        def patch(self, request, invoice_id):
            return self.execute(request, "update", invoice_id)

    urls = ModuleType("cross_adapter_invoice_urls")
    urls.urlpatterns = [
        path("contract-invoices/", InvoiceView.as_view()),
        path("contract-invoices/<int:invoice_id>/", InvoiceView.as_view()),
    ]
    settings.ROOT_URLCONF = urls
    settings.ALLOWED_HOSTS = ["testserver"]
    return SimpleNamespace(
        domain=domain,
        service=service,
        client=APIClient(),
        http_commands=http_commands,
        http_write_sets=http_write_sets,
    )


def submit(app, adapter, operation, invoice_id, values):
    """Capture only expected validation failures; unrelated exceptions must fail."""
    if adapter == "drf":
        if operation == "create":
            response = app.client.post("/contract-invoices/", values, format="json")
        else:
            response = app.client.patch(f"/contract-invoices/{invoice_id}/", values, format="json")
        assert response.status_code in {200, 201, 400}, response.data
        if response.status_code == 400:
            return tuple(Issue(code, tuple(path)) for code, path in response.json()["issues"])
        assert response.status_code == (201 if operation == "create" else 200)
        return ()
    try:
        if adapter == "document":
            app.service.import_document(document(operation, invoice_id, values))
        else:
            # Domain service takes a typed, already normalized sparse command.
            normalized = normalize_values(values)
            app.service.execute(
                InvoiceCommand(
                    operation, invoice_id, tuple(sorted(normalized.items())), frozenset(values)
                )
            )
    except VALIDATION_ERRORS as exc:
        return issues_from_validation(exc)
    return ()


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_equivalent_commands_have_same_decision_presence_and_stored_values(
    command_app, invoice_domain, validation_calls, db, case
):
    outcomes, commands = [], []
    for adapter in ADAPTERS:
        invoice_domain.model.objects.all().delete()
        command_app.service.commands.clear()
        command_app.service.write_sets.clear()
        command_app.http_commands.clear()
        command_app.http_write_sets.clear()
        invoice_domain.default.calls = 0
        pk = None
        if case["operation"] == "update":
            instance = invoice_domain.model.objects.create(**invoice_domain.payload)
            pk = instance.pk
            # Test-only corruption to exercise validation/repair of legacy state.
            if case.get("existing_changes"):
                invoice_domain.model.objects.filter(pk=pk).update(**case["existing_changes"])
        before = stored_rows(invoice_domain)
        raw = deepcopy(case["values"])
        validation_calls.reset_mock()
        issues = submit(command_app, adapter, case["operation"], pk, raw)
        expected_issues = tuple(Issue(code, tuple(path)) for code, path in case.get("issues", []))
        assert issues == expected_issues, (adapter, case["id"], issues)
        assert raw == case["values"]  # No caller-owned input mutation.
        assert invoice_domain.default.calls == case["default_calls"], adapter
        after = stored_rows(invoice_domain)
        if issues:
            assert after == before, (adapter, case["id"])
        else:
            assert len(after) == 1
            if pk is None:
                expected = typed_values(case["stored"])
                assert {key: after[0][key] for key in FIELDS} == expected
            else:
                expected = {**before[0], **typed_values(case["changes"])}
                assert after == [expected], adapter
            # Successful writes must reach real canonical validation of full state.
            candidates = [call.args[0] for call in validation_calls.call_args_list]
            assert candidates
            expected_business = {key: after[0][key] for key in FIELDS}
            assert any(
                all(candidate.get(key) == value for key, value in expected_business.items())
                for candidate in candidates
            )
            if pk is not None:
                updated = [
                    candidate
                    for candidate in candidates
                    if all(candidate.get(key) == value for key, value in expected_business.items())
                ]
                # The input boundary and ORM must both validate the merged update.
                assert len(updated) >= 2, adapter
        trace = command_app.http_commands if adapter == "drf" else command_app.service.commands
        if case.get("codec_rejected"):
            assert trace == []
            assert not validation_calls.called
        else:
            assert len(trace) == 1
            command = trace[0]
            assert command.supplied_fields == frozenset(case["values"])
            assert set(command.values()) == set(case["values"])
            assert command.schema_version == SCHEMA_VERSION
            assert command.policy_version == POLICY_VERSION
            assert command.expected_revision is None
            assert command.source == (
                Source("fictional-invoice-001", 7) if adapter == "document" else None
            )
            commands.append(replace(command, invoice_id=1 if pk is not None else None))
        write_sets = (
            command_app.http_write_sets if adapter == "drf" else command_app.service.write_sets
        )
        if not issues and pk is not None:
            assert write_sets == [frozenset(case["values"])]
        outcomes.append((issues, [{key: row[key] for key in FIELDS} for row in after]))
    assert outcomes[0] == outcomes[1] == outcomes[2]
    if commands:
        assert commands[0] == commands[1] == commands[2]


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize("note", ["omitted", None])
def test_repeat_update_after_default_switch_across_adapters(
    command_app, invoice_domain, invoice_default_switch, db, adapter, note
):
    with invoice_default_switch("USD") as usd:
        assert (
            submit(
                command_app,
                adapter,
                "create",
                None,
                {"title": "Default invoice", "amount": "5.00", "settlement_currency": "USD"},
            )
            == ()
        )
        row = stored_rows(invoice_domain)[0]
        assert row["currency"] == "USD"
        assert usd.calls == 1
        with invoice_default_switch("EUR") as eur:
            values = {"title": "Repeated update"}
            if note is None:
                values["note"] = None
            for _ in range(2):
                assert submit(command_app, adapter, "update", row["id"], values) == ()
                assert stored_rows(invoice_domain) == [{**row, **values}]
                assert usd.calls == 1
                assert eur.calls == 0
            assert (
                submit(
                    command_app,
                    adapter,
                    "create",
                    None,
                    {"title": "EUR control", "amount": "5.00", "settlement_currency": "EUR"},
                )
                == ()
            )
            assert eur.calls == 1
            assert usd.calls == 1
            assert stored_rows(invoice_domain)[1]["currency"] == "EUR"


@pytest.mark.parametrize(
    "values,expected",
    [
        ({}, {}),
        ({"note": None}, {"note": None}),
        ({"note": " "}, {"note": ""}),
        (
            {"amount": " 12.5 ", "currency": " usd "},
            {"amount": Decimal("12.50"), "currency": "USD"},
        ),
    ],
)
def test_document_codec_preserves_presence_without_sql_or_defaults(
    values, expected, invoice_domain, django_assert_num_queries, db
):
    raw = deepcopy(values)
    with django_assert_num_queries(0):
        command = parse_document(document("update", 1, raw))
    assert command.values() == expected
    assert command.supplied_fields == frozenset(expected)
    assert command.source == Source("fictional-invoice-001", 7)
    assert invoice_domain.default.calls == 0
    assert raw == values
    assert (
        len(
            {
                command_from_values("update", 1, {}),
                command_from_values("update", 1, {"note": None}),
                command_from_values("update", 1, {"note": ""}),
            }
        )
        == 3
    )


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        "null",
        '{"row":1,"row":2}',
        '{"values":{"amount":NaN}}',
        '{"values":{"note":null,"note":"overwritten"}}',
    ],
)
def test_bad_document_syntax_never_reaches_domain_or_persistence(command_app, db, text):
    before = stored_rows(command_app.domain)
    with pytest.raises(DocumentError):
        command_app.service.import_document(text)
    assert command_app.service.commands == []
    assert stored_rows(command_app.domain) == before
    assert command_app.domain.default.calls == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "other"},
        {"document_id": ""},
        {"row": True},
        {"row": 0},
        {"extra": 1},
    ],
)
def test_document_identity_and_format_are_checked(changes):
    data = json.loads(document("update", 1, {}))
    with pytest.raises(DocumentError):
        parse_document(json.dumps({**data, **changes}))


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "delete"},
        {"invoice_id": None},
        {"invoice_id": True},
        {"supplied_fields": frozenset({"currency"})},
        {"schema_version": "other"},
        {"policy_version": "other"},
        {"expected_revision": 1},
        {"items": (("currency", "usd"),), "supplied_fields": frozenset({"currency"})},
    ],
)
def test_typed_command_rejects_inconsistent_presence_and_unsupported_metadata(changes):
    command = command_from_values("update", 1, {})
    with pytest.raises(CommandRejectedError):
        replace(command, **changes)


def test_command_cannot_be_changed_through_input_or_returned_values():
    values = {"note": None}
    command = command_from_values("update", 1, values)
    values["note"] = "mutated input"
    command.values()["note"] = "mutated view"
    assert command.values() == {"note": None}
    with pytest.raises(FrozenInstanceError):
        command.operation = "create"
