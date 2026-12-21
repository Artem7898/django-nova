"""Optional django-import-export integration for integer primary keys."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.forms import ModelMultipleChoiceField
from import_export.widgets import ManyToManyWidget

from nova.typing.django import get_model_pk
from nova.validation._m2m import integer_key

if TYPE_CHECKING:
    _Widget = ManyToManyWidget[Any]
else:
    _Widget = ManyToManyWidget


class IntegerManyToManyWidget(_Widget):
    """Resolve an entire selection or reject it before the resource replaces links."""

    def clean(self, value: Any, row: Any = None, **kwargs: Any) -> Any:
        pk = get_model_pk(self.model)
        if not isinstance(pk, models.IntegerField) or self.field not in ("pk", pk.name):
            raise ImproperlyConfigured("IntegerManyToManyWidget requires an integer primary key.")

        if isinstance(value, str):
            items = value.split(self.separator)
        else:
            items = cast(list[object], value) if isinstance(value, list) else [value]
        keys = [integer_key(item) for item in items]
        # Only [] encodes an empty selection. In particular, 0 must reach
        # ManyToManyWidget as "0" rather than its falsey numeric form.
        encoded = self.separator.join(map(str, keys))
        candidates = super().clean(encoded, row=row, **kwargs)
        # The widget filters out unknown IDs. Check against the original
        # selection and return exactly the queryset validated by the form.
        return ModelMultipleChoiceField(queryset=candidates, required=False).clean(keys)
