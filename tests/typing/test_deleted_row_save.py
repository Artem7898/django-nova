"""A deleted row must not turn a partial update into an insert or lookup error."""

import pytest
from asgiref.sync import async_to_sync
from django.db import DatabaseError, connection, models, transaction
from django.db.models import F
from django.test.utils import CaptureQueriesContext

from tests.models import Article

pytestmark = pytest.mark.django_db


class DjangoArticle(models.Model):
    """Django control for Nova's Article."""

    title = models.CharField(max_length=200)
    body = models.TextField()
    views = models.IntegerField(default=0)
    published = models.BooleanField(default=False)

    class Meta:
        app_label = "tests"


def stale_article(model, deferred):
    saved = model.objects.create(title="original", body="body")
    target = model.objects.filter(pk=saved.pk)
    row = target.only("title").get() if deferred else target.get()
    target.delete()  # Keep the primary key on the caller's instance.
    row.title = "edited"
    return row


@pytest.mark.parametrize("asynchronous", [False, True], ids=["save", "asave"])
@pytest.mark.parametrize(
    "options",
    [
        pytest.param({}, id="implicit"),
        pytest.param({"update_fields": ["title"]}, id="explicit"),
        pytest.param({"force_update": True}, id="forced"),
    ],
)
def test_deferred_update_of_deleted_row_matches_django(options, asynchronous):
    for model in (DjangoArticle, Article):
        row = stale_article(model, deferred=True)
        original_pk = row.pk
        deferred = row.get_deferred_fields()
        save = async_to_sync(row.asave) if asynchronous else row.save
        with (
            CaptureQueriesContext(connection) as queries,
            pytest.raises(DatabaseError) as error,
            transaction.atomic(),
        ):
            save(**options)

        message = "Forced update" if options.get("force_update") else "Save with update_fields"
        assert str(error.value) == f"{message} did not affect any rows."
        if model is Article:
            assert isinstance(error.value.__cause__, Article.DoesNotExist)
        assert not any(q["sql"].startswith("INSERT ") for q in queries)
        assert (row.pk, row.title, row.get_deferred_fields()) == (original_pk, "edited", deferred)
        assert not model.objects.filter(pk=row.pk).exists()


def test_full_save_retains_django_insert_fallback():
    for model in (DjangoArticle, Article):
        row = stale_article(model, deferred=False)
        original_pk = row.pk
        row.save()
        assert model.objects.values_list("pk", "title", "body").get() == (
            original_pk,
            "edited",
            "body",
        )


def test_missing_expression_target_is_not_reinserted():
    row = stale_article(Article, deferred=True)
    row.views = increment = F("views") + 1
    with pytest.raises(DatabaseError, match="expression") as error:
        row.save()

    assert isinstance(error.value.__cause__, Article.DoesNotExist)
    assert row.views is increment
    assert row.get_deferred_fields() == {"body", "published"}
    assert not Article.objects.filter(pk=row.pk).exists()


def test_model_lookup_errors_are_not_missing_update_errors(monkeypatch):
    saved = Article.objects.create(title="original", body="body")
    row = Article.objects.only("title").get(pk=saved.pk)
    row.title = "edited"

    def check_related_record(self):
        Article.objects.exclude(pk=self.pk).get(pk=self.pk)

    monkeypatch.setattr(Article, "clean", check_related_record)
    with pytest.raises(Article.DoesNotExist):
        row.save()
    assert Article.objects.get(pk=row.pk).title == "original"


def test_standalone_refresh_keeps_django_lookup_error():
    row = stale_article(Article, deferred=True)
    with pytest.raises(Article.DoesNotExist):
        row.refresh_from_db()


@pytest.mark.parametrize("options", [{"force_insert": True}, {"update_fields": []}])
def test_non_updates_keep_the_lookup_error(options):
    row = stale_article(Article, deferred=True)
    with pytest.raises(Article.DoesNotExist):
        row.save(**options)
    assert not Article.objects.filter(pk=row.pk).exists()
