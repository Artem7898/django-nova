"""List creates must commit together on the model's write database."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connections, models
from django.db.utils import ConnectionHandler
from django.test.utils import override_settings
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer


class Headline(BaseModel):
    title: str


class Submission(NovaModel):
    title = models.CharField(max_length=40)
    reviewed = models.BooleanField(default=False)

    _nova_config = NovaConfig(pydantic_schema=Headline)

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.title == "blocked":
            raise ValidationError("Headline rejected.")


@pytest.fixture(params=["default", "editorial"])
def write_store(request, transactional_db):
    alias = request.param
    if alias == "default":
        yield alias
        return

    class Router:
        def db_for_write(self, model, **hints):
            return alias if model is Submission else None

    db = ConnectionHandler(
        {"default": {}, alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )[alias]
    connections[alias] = db
    try:
        with db.schema_editor() as editor:
            editor.create_model(Submission)
        with override_settings(DATABASE_ROUTERS=[Router()]):
            yield alias
    finally:
        del connections[alias]
        db.close()


def test_late_validation_failure_rolls_back_earlier_creates(write_store):
    request = to_drf_serializer(Submission)(
        data=[{"title": "first"}, {"title": "blocked"}], many=True
    )
    request.is_valid(raise_exception=True)

    with pytest.raises(NovaValidationError):
        request.save()

    assert not Submission.objects.using(write_store).exists()
    assert not Submission.objects.using("default").exists()


def test_valid_list_preserves_save_overrides_and_order(write_store):
    request = to_drf_serializer(Submission)(
        data=[{"title": "first"}, {"title": "second"}], many=True
    )
    request.is_valid(raise_exception=True)
    saved = request.save(reviewed=True)

    assert [item.title for item in saved] == ["first", "second"]
    assert list(
        Submission.objects.using(write_store).order_by("pk").values_list("title", "reviewed")
    ) == [("first", True), ("second", True)]
