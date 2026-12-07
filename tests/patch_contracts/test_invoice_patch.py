"""Public import → JSON parser → serializer → merged validation → ORM."""

from decimal import Decimal
from importlib import import_module
from types import ModuleType

import pytest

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
