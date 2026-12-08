"""Test-only application boundaries; none of these helpers are Nova public APIs."""

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import DecimalValidator
from pydantic import ValidationError as PydanticValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError

from nova.core.exceptions import NovaValidationError

FIELDS = frozenset({"title", "amount", "currency", "settlement_currency", "note"})
SCHEMA_VERSION = "invoice-fixture-v1"
POLICY_VERSION = "invoice-command-v1"


@dataclass(frozen=True, order=True)
class Issue:
    code: str
    path: tuple[str, ...]


class CommandRejectedError(ValueError):
    def __init__(self, *issues):
        self.issues = tuple(sorted(set(issues)))
        super().__init__(str(self.issues))


@dataclass(frozen=True)
class Source:
    document_id: str
    row: int


@dataclass(frozen=True)
class InvoiceCommand:
    """Immutable sparse values; presence survives normalization and validation."""

    operation: Literal["create", "update"]
    invoice_id: int | None
    items: tuple[tuple[str, str | Decimal | None], ...]
    supplied_fields: frozenset[str]
    schema_version: str = SCHEMA_VERSION
    policy_version: str = POLICY_VERSION
    expected_revision: None = None  # Revision checks belong to a later stage.
    source: Source | None = field(default=None, compare=False)

    def __post_init__(self):
        if (
            self.operation not in ("create", "update")
            or (self.operation == "create" and self.invoice_id is not None)
            or (
                self.operation == "update"
                and (type(self.invoice_id) is not int or self.invoice_id <= 0)
            )
            or self.schema_version != SCHEMA_VERSION
            or self.policy_version != POLICY_VERSION
            or self.expected_revision is not None
            or not isinstance(self.items, tuple)
            or not isinstance(self.supplied_fields, frozenset)
        ):
            raise CommandRejectedError(Issue("invalid_command", ()))
        if any(not isinstance(item, tuple) or len(item) != 2 for item in self.items):
            raise CommandRejectedError(Issue("invalid_command", ()))
        values = dict(self.items)
        if len(values) != len(self.items) or self.supplied_fields != values.keys():
            raise CommandRejectedError(Issue("invalid_command", ()))
        # A directly constructed domain command must obey the same codec.
        if normalize_values(values) != values:
            raise CommandRejectedError(Issue("not_normalized", ()))

    def values(self):
        return dict(self.items)


def normalize_values(values):
    """Declared application codec, not a replacement for full domain validation.

    Only supplied keys are visited. Monetary values use decimal strings/Decimal,
    never binary floats or implicit rounding. Limits match the fixture's column.
    String trimming and currency uppercasing happen before every persistence path.
    Null remains explicit and is accepted/rejected by the real domain validators.
    """
    if not isinstance(values, dict):
        raise CommandRejectedError(Issue("invalid_command", ()))
    unknown = set(values) - FIELDS
    if unknown:
        raise CommandRejectedError(*(Issue("unknown_field", (str(name),)) for name in unknown))
    result = {}
    for name, value in values.items():
        if value is None:
            result[name] = None
            continue
        if name == "amount":
            if not isinstance(value, (str, Decimal)):
                raise CommandRejectedError(Issue("invalid_field", (name,)))
            try:
                number = Decimal(value.strip()) if isinstance(value, str) else value
                if not number.is_finite():
                    raise InvalidOperation
                DecimalValidator(max_digits=8, decimal_places=2)(number)
            except (InvalidOperation, DjangoValidationError) as exc:
                raise CommandRejectedError(Issue("invalid_field", (name,))) from exc
            result[name] = number.quantize(Decimal("0.01"))
        else:
            if not isinstance(value, str):
                raise CommandRejectedError(Issue("invalid_field", (name,)))
            value = value.strip()
            result[name] = value.upper() if name.endswith("currency") else value
    return result


def command_from_values(operation, invoice_id, values, *, source=None):
    normalized = normalize_values(values)
    return InvoiceCommand(
        operation=operation,
        invoice_id=invoice_id,
        items=tuple(sorted(normalized.items())),
        supplied_fields=frozenset(values),
        source=source,
    )


class DocumentError(ValueError):
    """Document syntax/envelope error, outside domain-decision equivalence."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DocumentError(f"Duplicate document key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise DocumentError(f"Non-JSON constant: {value}")


def parse_document(text):
    """One fictional JSON document row, not a batch importer or OCR parser."""
    try:
        data = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DocumentError("Invalid JSON document") from exc
    required = {"format", "document_id", "row", "operation", "invoice_id", "values"}
    if (
        not isinstance(data, dict)
        or set(data) != required
        or data["format"] != "nova-invoice-document-v1"
        or not isinstance(data["document_id"], str)
        or not data["document_id"].strip()
        or type(data["row"]) is not int
        or data["row"] <= 0
    ):
        raise DocumentError("Invalid document envelope")
    return command_from_values(
        data["operation"],
        data["invoice_id"],
        data["values"],
        source=Source(data["document_id"], data["row"]),
    )


def issues_from_validation(exc):
    """Compare broad stable categories/paths, not framework-specific messages."""
    if isinstance(exc, CommandRejectedError):
        return exc.issues
    if isinstance(exc, PydanticValidationError):
        paths = [tuple(str(part) for part in error["loc"]) for error in exc.errors()]
    elif isinstance(exc, DRFValidationError):
        detail = exc.detail
        paths = [(str(key),) for key in detail] if isinstance(detail, dict) else [()]
    elif isinstance(exc, NovaValidationError):
        if isinstance(exc.__cause__, PydanticValidationError):
            return issues_from_validation(exc.__cause__)
        paths = [(str(key),) for key in exc.details] or [()]
    else:
        raise TypeError(f"Unexpected validation error: {type(exc).__name__}")
    return tuple(
        sorted(
            {
                Issue("invalid_state", ())
                if not path or path[0] in {"__root__", "non_field_errors"}
                else Issue("invalid_field", path)
                for path in paths
            }
        )
    )


VALIDATION_ERRORS = (
    CommandRejectedError,
    PydanticValidationError,
    DRFValidationError,
    NovaValidationError,
)


class InvoiceService:
    """Test application service using the real schema and NovaModel.save()."""

    def __init__(self, domain):
        self.domain = domain
        self.commands = []
        self.write_sets = []

    def execute(self, command):
        if not isinstance(command, InvoiceCommand):
            raise CommandRejectedError(Issue("invalid_command", ()))
        self.commands.append(command)
        values = command.values()
        instance = None
        if command.operation == "update":
            instance = self.domain.model.objects.get(pk=command.invoice_id)
            # Merge raw stored state first: a corrective update may repair it.
            candidate = {**instance.to_dict(), **values}
        else:
            candidate = values
        validated = self.domain.schema.model_validate(candidate)
        normalized = validated.model_dump()
        if instance is None:
            instance = self.domain.model(**normalized)
            self.write_sets.append(frozenset(normalized))
        else:
            self.write_sets.append(command.supplied_fields)
            for name in command.supplied_fields:
                setattr(instance, name, normalized[name])
        instance.save()  # Keep Django fields/Model.clean() and Nova validation real.
        return instance

    def import_document(self, text):
        return self.execute(parse_document(text))
