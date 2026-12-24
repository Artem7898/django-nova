"""A server-side counter update in DRF should follow the ORM expression contract."""

import pytest
from django.db import connection, models
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer

pytestmark = pytest.mark.django_db


class CounterSchema(BaseModel):
    title: str
    note: str
    views: int = Field(le=10)


class CounterEntry(NovaModel):
    title = models.CharField(max_length=40)
    note = models.CharField(max_length=40)
    views = models.IntegerField(default=0)

    _nova_config = NovaConfig(pydantic_schema=CounterSchema)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("current", [9, 10])
def test_partial_update_with_server_side_increment(current):
    row = CounterEntry.objects.create(title="draft", note="initial")
    request = to_drf_serializer(CounterEntry)(row, data={"title": "published"}, partial=True)
    request.is_valid(raise_exception=True)
    stored = CounterEntry.objects.filter(pk=row.pk)
    assert stored.update(views=current, note="other writer") == 1

    with CaptureQueriesContext(connection) as queries:
        if current == 9:
            result = request.save(views=F("views") + 1)
            assert result.views == request.data["views"] == 10
        else:
            with pytest.raises(ValidationError) as rejected:
                request.save(views=F("views") + 1)
            assert rejected.value.get_codes() == {"views": ["less_than_equal"]}

    updates = [query["sql"] for query in queries if query["sql"].startswith("UPDATE ")]
    if current == 9:
        assert len(updates) == 1
        assert connection.ops.quote_name("note") not in updates[0]
    else:
        assert not updates
    title = "published" if current == 9 else "draft"
    assert stored.values_list("title", "views", "note").get() == (title, 10, "other writer")
