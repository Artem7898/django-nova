"""Repeat a composite identity without attempting to update its columns."""

import pytest
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer

pytestmark = pytest.mark.django_db

if hasattr(models, "CompositePrimaryKey"):

    class EditionInput(BaseModel):
        tenant: int
        number: int
        title: str

    class Edition(NovaModel):
        pk = models.CompositePrimaryKey("tenant", "number")
        tenant = models.IntegerField()
        number = models.IntegerField()
        title = models.CharField(max_length=32)
        _nova_config = NovaConfig(pydantic_schema=EditionInput)

        class Meta:
            app_label = "tests"

    class Publisher(models.Model):
        class Meta:
            app_label = "tests"

    class PublishedEdition(NovaModel):
        pk = models.CompositePrimaryKey("tenant_id", "number")
        tenant = models.ForeignKey(Publisher, on_delete=models.CASCADE)
        number = models.IntegerField()
        title = models.CharField(max_length=32)
        _nova_config = NovaConfig(pydantic_schema=EditionInput)

        class Meta:
            app_label = "tests"

    @pytest.fixture(params=[Edition, PublishedEdition])
    def editions(request):
        model = request.param
        if model is PublishedEdition:
            Publisher.objects.bulk_create([Publisher(pk=7), Publisher(pk=8)])
        model.objects.bulk_create(
            [
                model(pk=(7, 1), title="first"),
                model(pk=(8, 1), title="second"),
                model(pk=(7, 2), title="third"),
            ]
        )
        return model

    @pytest.mark.parametrize(
        ("payload", "status"),
        [
            ({"title": "new"}, 200),
            ({"tenant": 7, "number": 1, "title": "new"}, 200),
            ({"tenant": 7}, 200),
            ({"tenant": 8, "title": "new"}, 400),
            ({"number": 2, "title": "new"}, 400),
        ],
    )
    def test_patch_checks_components_but_never_updates_them(editions, payload, status):
        class EditionView(ModelViewSet):
            queryset = editions.objects.all()
            serializer_class = to_drf_serializer(editions)

        request = APIRequestFactory().patch("/", payload, format="json")
        with CaptureQueriesContext(connection) as queries:
            response = EditionView.as_view({"patch": "partial_update"})(request, pk=(7, 1))

        assert response.status_code == status
        changed = status == 200 and "title" in payload
        updates = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
        if changed:
            [update] = updates
            assignments = update.split(" SET ")[1].split(" WHERE ")[0]
            assert '"title"' in assignments
            assert "tenant" not in assignments and "number" not in assignments
        else:
            assert not updates
        if status == 400:
            assert response.data["pk"][0].code == "immutable"
        assert dict(editions.objects.values_list("pk", "title")) == {
            (7, 1): "new" if changed else "first",
            (8, 1): "second",
            (7, 2): "third",
        }

    @pytest.mark.parametrize("tenant", [7, 8])
    def test_save_override_checks_foreign_key_attname(tenant):
        row = PublishedEdition.objects.create(
            tenant=Publisher.objects.create(pk=7), number=1, title="first"
        )
        form = to_drf_serializer(PublishedEdition)(row, data={"title": "updated"}, partial=True)
        form.is_valid(raise_exception=True)
        if tenant == 7:
            form.save(tenant_id=tenant)
        else:
            with pytest.raises(ValidationError) as error:
                form.save(tenant_id=tenant)
            assert error.value.get_codes() == {"pk": ["immutable"]}
        expected = "updated" if tenant == 7 else "first"
        assert PublishedEdition.objects.values_list("pk", "title").get() == ((7, 1), expected)
