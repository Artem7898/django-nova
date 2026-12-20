"""Pydantic object and collection shapes can describe a single JSON column."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, create_model

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from nova.query import build_query_plan


class Contact(BaseModel):
    name: str


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("collection", [False, True], ids=["object", "list"])
@isolate_apps()
def test_json_stays_local_below_a_real_relation(collection, django_assert_num_queries):
    value = {"name": "Ada"}
    payload = [value] if collection else value
    payload_type = list[Contact] if collection else Contact
    card_schema = create_model("CardSchema", payload=(payload_type, ...))
    envelope_schema = create_model("EnvelopeSchema", card=(card_schema, ...))

    class Card(NovaModel):
        payload = models.JSONField()
        _nova_config = NovaConfig(pydantic_schema=card_schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    class Envelope(NovaModel):
        card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=envelope_schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    with connection.schema_editor() as ddl:
        ddl.create_model(Card)
        ddl.create_model(Envelope)
    try:
        card = Card.objects.create(payload=payload)
        Envelope.objects.create(card=card)
        for model, expected in [
            (Card, {"payload": payload}),
            (Envelope, {"card": {"payload": payload}}),
        ]:
            with django_assert_num_queries(1):
                assert model.objects.all().auto().get().to_pydantic().model_dump() == expected

            async def render(cls):
                (row,) = await cls.async_objects.all().aauto().alist()
                return row.to_pydantic().model_dump()

            assert async_to_sync(render)(model) == expected

        assert build_query_plan(Card).is_empty()
        plan = build_query_plan(Envelope)
        assert plan.select_related == ["card"]
        assert plan.prefetch_related == []
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Envelope)
            ddl.delete_model(Card)
