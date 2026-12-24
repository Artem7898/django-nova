"""Model validation can reject a write after DRF accepts the request."""

import traceback

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import OperationalError, models
from django.test import override_settings
from pydantic import BaseModel
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, Author, Tag

pytestmark = pytest.mark.django_db
MARKER = "unpublished-review-comment"


class Proposal(BaseModel):
    title: str


class EditorialEntry(NovaModel):
    title = models.CharField(max_length=50)
    private_note = models.CharField(max_length=50, default=MARKER)
    _nova_config = NovaConfig(pydantic_schema=Proposal)

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.title == "blocked":
            raise DjangoValidationError({"title": self.private_note})
        if self.title == "hidden":
            raise DjangoValidationError({"private_note": self.private_note})
        if self.title == "custom":
            raise NovaValidationError(
                self.private_note, details={self.private_note: self.private_note}
            )


class EntryView(ModelViewSet):
    queryset = EditorialEntry.objects.all()
    serializer_class = to_drf_serializer(EditorialEntry)


@pytest.mark.parametrize(
    ("method", "action"), [("post", "create"), ("put", "update"), ("patch", "partial_update")]
)
def test_late_model_rejection_becomes_http_400(method, action):
    kwargs = {}
    if method != "post":
        kwargs["pk"] = EditorialEntry.objects.create(title="draft").pk
    before = list(EditorialEntry.objects.values())
    factory = APIRequestFactory()
    request = getattr(factory, method)("/", {"title": "blocked"}, format="json")

    response = EntryView.as_view({method: action})(request, **kwargs)

    assert response.status_code == 400
    assert response.data == {"title": ["Invalid value (invalid)."]}
    assert response.data["title"][0].code == "invalid"
    assert MARKER not in response.render().content.decode()
    assert list(EditorialEntry.objects.values()) == before


@pytest.mark.parametrize("title", ["hidden", "custom"])
@override_settings(REST_FRAMEWORK={"NON_FIELD_ERRORS_KEY": "general"})
def test_hidden_or_unknown_fields_use_a_safe_configured_key(title):
    serializer = EntryView.serializer_class(data={"title": title})
    serializer.is_valid(raise_exception=True)

    with pytest.raises(DRFValidationError) as result:
        serializer.save()

    failure = result.value
    assert failure.detail == {"general": ["Invalid value (invalid)."]}
    assert failure.get_codes() == {"general": ["invalid"]}
    assert failure.__context__ is failure.__cause__ is None
    assert MARKER not in repr((failure.args, vars(failure)))
    assert MARKER not in "".join(traceback.format_exception(failure))
    assert not EditorialEntry.objects.exists()


@pytest.mark.parametrize("many", [False, True])
def test_nova_error_contract_and_atomicity_are_preserved(many):
    blocked = {"title": "blocked"}
    payload = [{"title": "first"}, blocked] if many else blocked
    serializer = EntryView.serializer_class(data=payload, many=many)
    serializer.is_valid(raise_exception=True)

    with pytest.raises(NovaValidationError, match="Django model validation failed") as result:
        serializer.save()

    assert isinstance(result.value, DRFValidationError)
    assert result.value.details == {"title": "invalid"}
    assert result.value.get_codes() == {"title": ["invalid"]}
    assert not EditorialEntry.objects.exists()


@pytest.mark.parametrize("many", [False, True])
def test_many_to_many_save_errors_are_converted_after_rollback(monkeypatch, many):
    def reject(self):
        if self.title == "blocked":
            raise DjangoValidationError({"title": MARKER})

    monkeypatch.setattr(ArticleWithRelations, "clean", reject)
    author = Author.objects.create(name="Writer")
    tag = Tag.objects.create(name="Example")
    payload = {"title": "blocked", "author": author.pk, "tags": [tag.pk]}
    serializer = to_drf_serializer(ArticleWithRelations)(
        data=[{**payload, "title": "valid"}, payload] if many else payload, many=many
    )
    serializer.is_valid(raise_exception=True)

    with pytest.raises(DRFValidationError) as result:
        serializer.save()

    assert result.value.get_codes() == {"title": ["invalid"]}
    assert not ArticleWithRelations.objects.exists()
    assert not ArticleWithRelations.tags.through.objects.exists()


@pytest.mark.parametrize("error", [RuntimeError, OperationalError])
def test_save_does_not_mask_unrelated_failures(error, monkeypatch):
    def fail(self):
        raise error("unavailable")

    monkeypatch.setattr(EditorialEntry, "clean", fail)
    serializer = EntryView.serializer_class(data={"title": "entry"})
    serializer.is_valid(raise_exception=True)

    with pytest.raises(error, match="unavailable"):
        serializer.save()

    assert not EditorialEntry.objects.exists()


def test_signal_rejection_rolls_back_the_insert():
    def reject(**kwargs):
        raise NovaValidationError(MARKER)

    serializer = EntryView.serializer_class(data={"title": "entry"})
    serializer.is_valid(raise_exception=True)
    models.signals.post_save.connect(reject, sender=EditorialEntry)
    try:
        with pytest.raises(DRFValidationError) as caught:
            serializer.save()
    finally:
        models.signals.post_save.disconnect(reject, sender=EditorialEntry)
    assert caught.value.get_codes() == {"non_field_errors": ["invalid"]}
    assert not EditorialEntry.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_post_commit_failure_does_not_look_like_a_rejected_write():
    from django.db import transaction

    def failed_notification():
        raise NovaValidationError("Notification failed.")

    def notify(using, **kwargs):
        transaction.on_commit(failed_notification, using=using)

    serializer = EntryView.serializer_class(data={"title": "entry"})
    serializer.is_valid(raise_exception=True)
    models.signals.post_save.connect(notify, sender=EditorialEntry)
    try:
        with pytest.raises(NovaValidationError, match=r"Notification failed\.") as caught:
            serializer.save()
    finally:
        models.signals.post_save.disconnect(notify, sender=EditorialEntry)
    assert not isinstance(caught.value, DRFValidationError)
    assert EditorialEntry.objects.get().title == "entry"
