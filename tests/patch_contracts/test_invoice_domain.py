"""Presence is independent of the value produced by domain validation."""

import pytest
from pydantic import ValidationError


def test_omitted_currency_runs_creation_default_without_becoming_explicit(invoice_domain):
    data = {**invoice_domain.payload, "settlement_currency": "EUR"}
    del data["currency"]

    result = invoice_domain.schema.model_validate(data)

    assert result.currency == "EUR"
    assert invoice_domain.default.calls == 1
    assert "currency" not in result.model_fields_set
    assert "currency" not in result.model_dump(exclude_unset=True)
    assert "currency" not in data


def test_explicit_null_currency_is_invalid_and_does_not_run_default(invoice_domain):
    with pytest.raises(ValidationError) as error:
        invoice_domain.schema.model_validate({**invoice_domain.payload, "currency": None})

    assert error.value.errors()[0]["loc"] == ("currency",)
    assert invoice_domain.default.calls == 0


def test_explicit_currency_is_preserved_without_default(invoice_domain):
    result = invoice_domain.schema.model_validate(invoice_domain.payload)

    assert result.currency == "USD"
    assert "currency" in result.model_fields_set
    assert result.model_dump(exclude_unset=True)["currency"] == "USD"
    assert invoice_domain.default.calls == 0


def test_omitted_nullable_note_differs_from_explicit_null(invoice_domain):
    data = dict(invoice_domain.payload)
    del data["note"]

    omitted = invoice_domain.schema.model_validate(data)
    explicit_null = invoice_domain.schema.model_validate({**data, "note": None})

    assert omitted.note == "Default memo"
    assert "note" not in omitted.model_fields_set
    assert "note" not in omitted.model_dump(exclude_unset=True)
    assert explicit_null.note is None
    assert "note" in explicit_null.model_fields_set
    assert explicit_null.model_dump(exclude_unset=True)["note"] is None
    assert invoice_domain.default.calls == 0


@pytest.mark.parametrize("note", [None, "Customer memo"])
def test_model_schema_roundtrip_preserves_explicit_values(invoice_domain, note):
    schema = invoice_domain.schema.model_validate({**invoice_domain.payload, "note": note})
    model = invoice_domain.model.from_pydantic(schema)

    assert model.to_dict()["note"] == note
    assert model.to_dict()["currency"] == "USD"
    assert model.to_pydantic().model_dump() == schema.model_dump()
    assert invoice_domain.default.calls == 0


def test_domain_rule_needs_the_existing_currency(invoice_domain):
    with pytest.raises(ValidationError, match="invoice and settlement currencies must match"):
        invoice_domain.schema.model_validate(
            {**invoice_domain.payload, "settlement_currency": "EUR"}
        )

    assert invoice_domain.default.calls == 0


def test_default_switch_updates_compiled_schema_and_restores_both_bindings(
    invoice_domain, invoice_default_switch
):
    data = {key: value for key, value in invoice_domain.payload.items() if key != "currency"}

    def observe(currency):
        payload = {**data, "settlement_currency": currency}
        assert invoice_domain.schema.model_validate(payload).currency == currency
        assert invoice_domain.model(**payload).currency == currency

    # Warm both default paths, including Django's cached _get_default.
    observe("EUR")
    assert invoice_domain.default.calls == 2
    with invoice_default_switch("USD") as usd:
        observe("USD")
        assert usd.calls == 2
        with (
            pytest.raises(RuntimeError, match="restore defaults"),
            invoice_default_switch("EUR") as eur,
        ):
            observe("EUR")
            assert eur.calls == 2
            raise RuntimeError("restore defaults")
        observe("USD")
        assert usd.calls == 4
        assert eur.calls == 2
    observe("EUR")
    assert invoice_domain.default.calls == 4
    assert usd.calls == 4
