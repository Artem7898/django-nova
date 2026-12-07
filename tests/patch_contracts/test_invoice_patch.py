"""Public import → JSON parser → serializer → merged validation → ORM."""

from decimal import Decimal
from importlib import import_module
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from django.db import connection, transaction

pytest.importorskip("rest_framework", reason="PATCH contracts require the drf extra")

from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient
from rest_framework.viewsets import ModelViewSet

from nova.core.exceptions import NovaValidationError


@pytest.fixture(params=["nova.ecosystem", "nova.ecosystem.drf"])
def serializer_cls(request, invoice_domain):
    factory = import_module(request.param).to_drf_serializer
    return factory(invoice_domain.model)


@pytest.fixture
def invoice_api(serializer_cls, invoice_domain, settings):
    class InvoiceViewSet(ModelViewSet):
        queryset = invoice_domain.model.objects.all()
        serializer_class = serializer_cls
        authentication_classes = []
        permission_classes = []

    router = SimpleRouter()
    router.register("invoices", InvoiceViewSet, basename="patch-invoice")
    urls = ModuleType("invoice_patch_urls")
    urls.urlpatterns = router.urls
    settings.ROOT_URLCONF = urls
    settings.ALLOWED_HOSTS = ["testserver"]
    return APIClient()


def stored_rows(invoice_domain):
    return list(invoice_domain.model.objects.order_by("pk").values())


@pytest.mark.parametrize("data", [{}, {"title": "Updated invoice"}])
def test_serializer_preserves_sparse_write_set(serializer_cls, invoice_domain, saved_invoice, data):
    before = stored_rows(invoice_domain)
    serializer = serializer_cls(saved_invoice, data=data, partial=True)

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == data
    assert serializer.initial_data == data
    assert saved_invoice.currency == "USD"
    assert saved_invoice.note == "Customer memo"
    assert stored_rows(invoice_domain) == before
    assert invoice_domain.default.calls == 0


def test_serializer_retains_explicit_null(serializer_cls, invoice_domain, saved_invoice):
    before = stored_rows(invoice_domain)
    serializer = serializer_cls(saved_invoice, data={"note": None}, partial=True)

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == {"note": None}
    assert saved_invoice.note == "Customer memo"
    assert stored_rows(invoice_domain) == before
    assert invoice_domain.default.calls == 0


def test_patch_canary_keeps_nondefault_currency_and_validates_merged_object(
    invoice_api, invoice_domain, saved_invoice, validation_calls
):
    before = stored_rows(invoice_domain)[0]

    response = invoice_api.patch(
        f"/invoices/{saved_invoice.pk}/", {"title": "Updated invoice"}, format="json"
    )

    assert response.status_code == 200, response.data
    assert response.json()["currency"] == "USD"
    assert stored_rows(invoice_domain) == [{**before, "title": "Updated invoice"}]
    assert invoice_domain.default.calls == 0
    candidates = [call.args[0] for call in validation_calls.call_args_list]
    # Both the adapter and save() must validate the complete updated state.
    updated = [candidate for candidate in candidates if candidate["title"] == "Updated invoice"]
    assert len(updated) >= 2
    assert all(
        candidate["currency"] == candidate["settlement_currency"] == "USD"
        and candidate["amount"] == Decimal("12.50")
        and candidate["note"] == "Customer memo"
        for candidate in updated
    )


@pytest.mark.parametrize("data", [{}, {"note": None}, {"note": ""}])
def test_patch_distinguishes_absence_null_and_blank(
    invoice_api, invoice_domain, saved_invoice, data
):
    before = stored_rows(invoice_domain)[0]

    response = invoice_api.patch(f"/invoices/{saved_invoice.pk}/", data, format="json")

    assert response.status_code == 200, response.data
    assert stored_rows(invoice_domain) == [{**before, **data}]
    assert response.json()["note"] == data.get("note", "Customer memo")
    assert response.json()["currency"] == "USD"
    assert invoice_domain.default.calls == 0


def test_patch_can_explicitly_change_both_currencies(invoice_api, invoice_domain, saved_invoice):
    before = stored_rows(invoice_domain)[0]
    data = {"currency": "EUR", "settlement_currency": "EUR"}

    response = invoice_api.patch(f"/invoices/{saved_invoice.pk}/", data, format="json")

    assert response.status_code == 200, response.data
    assert stored_rows(invoice_domain) == [{**before, **data}]
    assert invoice_domain.default.calls == 0


@pytest.mark.parametrize(
    ("invalid", "error_key"),
    [
        ({"currency": None}, "currency"),
        ({"amount": "0"}, "amount"),
        ({"settlement_currency": "EUR"}, "non_field_errors"),
    ],
    ids=["explicit-null", "field-validation", "merged-domain-validation"],
)
def test_rejected_patch_leaves_entire_row_unchanged(
    invoice_api, invoice_domain, saved_invoice, invalid, error_key
):
    before = stored_rows(invoice_domain)
    data = {"title": "Must not be persisted", "note": None, **invalid}

    response = invoice_api.patch(f"/invoices/{saved_invoice.pk}/", data, format="json")

    assert response.status_code == 400, response.data
    assert error_key in response.json()
    assert stored_rows(invoice_domain) == before
    saved_invoice.refresh_from_db()
    assert saved_invoice.currency == "USD"
    assert saved_invoice.note == "Customer memo"
    assert invoice_domain.default.calls == 0


def test_save_time_rejection_leaves_database_unchanged(invoice_api, invoice_domain, saved_invoice):
    before = stored_rows(invoice_domain)

    # The existing API deliberately propagates ORM validation errors to the app.
    with pytest.raises(NovaValidationError, match="Django model validation failed"):
        invoice_api.patch(
            f"/invoices/{saved_invoice.pk}/",
            {"title": "Rejected by model clean", "note": None},
            format="json",
        )

    assert stored_rows(invoice_domain) == before
    assert invoice_domain.default.calls == 0


def test_post_default_is_evaluated_once_and_not_repeated_on_patch(invoice_api, invoice_domain, db):
    response = invoice_api.post(
        "/invoices/",
        {"title": "Factory invoice", "amount": "5.00", "settlement_currency": "EUR"},
        format="json",
    )
    assert response.status_code == 201, response.data
    assert response.json()["currency"] == "EUR"
    assert invoice_domain.default.calls == 1
    pk = response.json()["id"]

    updated = invoice_api.patch(f"/invoices/{pk}/", {"title": "Updated factory"}, format="json")

    assert updated.status_code == 200, updated.data
    invoice = invoice_domain.model.objects.get(pk=pk)
    assert invoice.title == "Updated factory"
    assert invoice.currency == "EUR"
    assert invoice_domain.default.calls == 1


@pytest.fixture
def changed_default_invoice(invoice_api, invoice_domain, invoice_default_switch, transactional_db):
    """Commit USD before replacing the live creation default with a new EUR factory."""
    assert connection.get_autocommit()
    assert not connection.in_atomic_block
    data = {key: value for key, value in invoice_domain.payload.items() if key != "currency"}
    with invoice_default_switch("USD") as usd:
        committed = Mock()
        with transaction.atomic():
            created = invoice_api.post("/invoices/", data, format="json")
            assert created.status_code == 201, created.data
            transaction.on_commit(committed)
            committed.assert_not_called()
        committed.assert_called_once_with()
        assert not connection.in_atomic_block
        pk = created.json()["id"]
        before = invoice_domain.model.objects.values().get(pk=pk)
        assert before["currency"] == before["settlement_currency"] == "USD"
        assert usd.calls == 1
        with invoice_default_switch("EUR") as eur:
            assert eur is not usd
            assert eur.calls == 0
            assert invoice_domain.default.calls == 0
            yield SimpleNamespace(pk=pk, before=before, usd=usd, eur=eur)


def assert_eur_control_create(invoice_api, invoice_domain, changed):
    """Prove the replacement factory is active after all no-default assertions."""
    assert changed.usd.calls == 1
    assert changed.eur.calls == 0
    created = invoice_api.post(
        "/invoices/",
        {"title": "EUR control", "amount": "5.00", "settlement_currency": "EUR"},
        format="json",
    )
    assert created.status_code == 201, created.data
    assert created.json()["currency"] == "EUR"
    control = invoice_domain.model.objects.get(pk=created.json()["id"])
    assert control.currency == control.settlement_currency == "EUR"
    assert control.pk != changed.pk
    assert changed.usd.calls == 1
    assert changed.eur.calls == 1
    assert invoice_domain.default.calls == 0


@pytest.mark.parametrize(
    "data",
    [{"title": "Repeated PATCH"}, {"title": "Repeated PATCH", "note": None}],
    ids=["omitted-note", "explicit-null-note"],
)
def test_repeated_patch_preserves_usd_after_creation_default_changes(
    invoice_api, invoice_domain, changed_default_invoice, validation_calls, data
):
    changed = changed_default_invoice
    expected = {**changed.before, **data}
    url = f"/invoices/{changed.pk}/"
    for _ in range(2):
        validation_calls.reset_mock()
        response = invoice_api.patch(url, data, format="json")
        assert response.status_code == 200, response.data
        assert response.json()["currency"] == "USD"
        # A new ORM read compares all columns after each real HTTP request.
        assert stored_rows(invoice_domain) == [expected]
        assert changed.usd.calls == 1
        assert changed.eur.calls == 0
        assert invoice_domain.default.calls == 0
        candidates = [call.args[0] for call in validation_calls.call_args_list]
        updated = [candidate for candidate in candidates if candidate["title"] == data["title"]]
        assert len(updated) >= 2  # Real adapter and ORM validation, not a replacement stub.
        assert all(
            candidate["currency"] == candidate["settlement_currency"] == "USD"
            and candidate["amount"] == Decimal("12.50")
            and candidate["note"] == expected["note"]
            for candidate in updated
        )
    assert_eur_control_create(invoice_api, invoice_domain, changed)
    assert invoice_domain.model.objects.values().get(pk=changed.pk) == expected


@pytest.mark.parametrize(
    ("invalid", "error_key"),
    [
        ({"currency": None}, "currency"),
        ({"amount": "0"}, "amount"),
        ({"settlement_currency": "EUR"}, "non_field_errors"),
        ({"title": "Rejected by model clean"}, None),
    ],
    ids=["explicit-null", "field-validation", "omitted-currency-domain-rule", "model-clean"],
)
def test_rejected_patch_after_default_change_preserves_committed_row(
    invoice_api, invoice_domain, changed_default_invoice, invalid, error_key
):
    changed = changed_default_invoice
    data = {"title": "Must not be persisted", "note": None, **invalid}
    for _ in range(2):
        if error_key is None:
            with pytest.raises(NovaValidationError, match="Django model validation failed"):
                invoice_api.patch(f"/invoices/{changed.pk}/", data, format="json")
        else:
            response = invoice_api.patch(f"/invoices/{changed.pk}/", data, format="json")
            assert response.status_code == 400, response.data
            assert error_key in response.json()
        assert stored_rows(invoice_domain) == [changed.before]
        assert changed.usd.calls == 1
        assert changed.eur.calls == 0
        assert invoice_domain.default.calls == 0
    assert_eur_control_create(invoice_api, invoice_domain, changed)
    assert invoice_domain.model.objects.values().get(pk=changed.pk) == changed.before
