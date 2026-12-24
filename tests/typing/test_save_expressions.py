"""Validated F updates must use the stored row and leave concrete values on success."""

import pytest
from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import DatabaseError, connection, models
from django.db.models import F, Q, Value
from django.db.models.functions import Upper
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel, Field

from nova import NovaConfig, NovaModel, TypedField
from nova.core.exceptions import NovaValidationError
from tests.models import Article

pytestmark = pytest.mark.django_db


@pytest.fixture(params=[True, False], ids=["strict", "relaxed"])
def articles(request, monkeypatch):
    monkeypatch.setattr(Article, "_nova_config", NovaConfig(strict_validation=request.param))
    return Article.objects


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize(
    ("field", "expression"),
    [
        ("views", F("views") + Value("wrong type")),
        ("title", F("missing")),
        ("title", F("owner__name")),
        ("title", F("title") + 1),
        ("title", Upper(F("title"))),
        ("title", Q(pk=1)),
    ],
)
def test_save_rejects_unsupported_expressions_before_field_coercion(
    articles, field, expression, partial
):
    article = articles.create(title="original", body="text", views=7)
    setattr(article, field, expression)
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as error:
        article.save(update_fields=[field] if partial else None)

    assert error.value.details == {field: "unsupported_expression"}
    assert "QuerySet.update()" in str(error.value)
    assert not any(query["sql"].startswith("UPDATE ") for query in queries)
    assert getattr(article, field) is expression
    assert articles.values_list("title", "views").get() == ("original", 7)


@pytest.mark.parametrize("exists", [True, False], ids=["update", "insert"])
@pytest.mark.parametrize("field", ["views", "title"])
@pytest.mark.parametrize("supported", [True, False])
def test_update_or_create_expressions(articles, exists, field, supported):
    if exists:
        articles.create(pk=10, title="original", body="text", views=7)
    defaults = {"title": "changed", "views": 0, "body": "text"}
    defaults[field] = F("views") + 1 if field == "views" else F("title")

    if not supported:
        defaults[field] = F("views") + Value("invalid") if field == "views" else Upper(F("title"))
    if exists and supported:
        article, created = articles.update_or_create(pk=10, defaults=defaults)
        assert not created
        expected = ("changed", 8) if field == "views" else ("original", 0)
        assert (article.title, article.views) == expected
        assert articles.values_list("title", "views").get() == expected
        return

    with pytest.raises(NovaValidationError) as error:
        articles.update_or_create(pk=10, defaults=defaults)

    assert error.value.details == {field: "unsupported_expression"}
    if exists:
        assert articles.values_list("title", "views").get() == ("original", 7)
    else:
        assert not articles.exists()


def test_update_or_create_only_validates_the_selected_defaults(articles):
    article, created = articles.update_or_create(
        pk=20,
        defaults={"views": F("views") + 1},
        create_defaults={"title": "new", "body": "text", "views": 1},
    )
    assert created and article.views == 1
    article, created = articles.update_or_create(pk=20, defaults={"views": 2})
    assert not created and articles.get().views == article.views == 2


def test_query_update_still_increments_on_the_database(articles):
    article = articles.create(title="original", body="text", views=7)
    assert articles.filter(pk=article.pk).update(views=F("views") + 1) == 1
    article.refresh_from_db()
    assert article.views == 8


def test_expression_error_does_not_render_inputs(articles):
    article = articles.create(title="original", body="text")
    article.views = F("views") + Value("private-input")
    with pytest.raises(NovaValidationError) as error:
        article.save()
    assert error.value.details == {"views": "unsupported_expression"}
    assert "private-input" not in str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("partial", [False, True])
def test_save_uses_sql_and_does_not_replay_an_increment(articles, partial):
    row = articles.create(title="old", body="text", views=1)
    articles.filter(pk=row.pk).update(title="committed", views=7)
    row.views = F("views") + 1
    row.title = F("title")
    with CaptureQueriesContext(connection) as queries:
        row.save(update_fields=["views", "title"] if partial else None)
    writes = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
    assert len(writes) == 1 and '"views" + 1' in writes[0]
    assert (row.title, row.views) == ("committed", 8)
    row.save()
    assert articles.values_list("title", "views").get() == ("committed", 8)


def test_expressions_use_original_columns_and_preserve_deferred_fields(articles):
    pk = articles.create(title="unchanged", body="other", views=2).pk
    row = articles.only("title").get(pk=pk)
    row.title = F("body")
    row.views = (F("views") + F("views")) * 3 - 1
    row.save()
    assert row.get_deferred_fields() == {"body", "published"}
    assert (row.title, row.views) == ("other", 11)
    assert articles.values_list("title", "body", "views").get() == ("other", "other", 11)


def test_async_save_is_a_single_increment(articles):
    row = articles.create(title="A", body="B", views=1)
    row.views = F("views") + 4
    async_to_sync(row.asave)(update_fields=["views"])
    assert row.views == articles.get().views == 5


class CountSchema(BaseModel):
    count: int = Field(le=10)
    limit: int


class Counter(NovaModel):
    count = TypedField(models.IntegerField(validators=[MinValueValidator(0)]))
    limit = models.IntegerField()
    _nova_config = NovaConfig(pydantic_schema=CountSchema)

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.count > self.limit:
            raise ValidationError({"count": "over limit"})


@pytest.mark.parametrize("step,error", [(-3, "min_value"), (9, "less_than_equal"), (4, "invalid")])
def test_expression_candidates_run_all_validators_before_update(step, error):
    row = Counter.objects.create(count=2, limit=5)
    expression = F("count") + step
    row.count = expression
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as caught:
        row.save()
    assert caught.value.details == {"count": error}
    assert row.count is expression
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert Counter.objects.get().count == 2


def test_partial_expression_rechecks_stored_limit_and_can_retry():
    row = Counter.objects.create(count=2, limit=5)
    row.limit = 10
    row.count = F("count") + 4
    with pytest.raises(NovaValidationError, match="count=invalid"):
        row.save(update_fields=["count"])
    assert Counter.objects.get().count == 2
    row.save(update_fields=["count", "limit"])
    assert row.count == 6
    assert Counter.objects.values_list("count", "limit").get() == (6, 10)


def test_changed_expression_result_rolls_back_before_commit(articles):
    row = articles.create(title="A", body="B", views=1)
    row.views = expression = F("views") + 2

    def change_input(sender, **kwargs):
        sender.objects.filter(pk=row.pk).update(views=10)

    pre_save.connect(change_input, sender=Article)
    try:
        with pytest.raises(NovaValidationError, match="expression_changed"):
            row.save()
    finally:
        pre_save.disconnect(change_input, sender=Article)
    assert row.views is expression and articles.get().views == 1


def test_missing_row_is_never_reinserted(articles):
    row = articles.create(title="A", body="B")
    articles.filter(pk=row.pk).delete()
    row.views = F("views") + 1
    with pytest.raises(DatabaseError):
        row.save()
    assert not articles.exists()


@pytest.mark.parametrize("force", [False, True])
def test_new_instances_cannot_reference_a_database_row(articles, force):
    original = articles.create(title="A", body="B", views=5)
    draft = Article(pk=original.pk, title="C", body="D", views=F("views") + 1)
    with pytest.raises(NovaValidationError, match="unsupported_expression"):
        draft.save(force_insert=force)
    assert articles.values_list("title", "views").get() == ("A", 5)


def test_clean_cannot_replace_an_expression_with_a_different_valid_result(articles, monkeypatch):
    row = articles.create(title="A", body="B", views=3)
    row.views = expression = F("views") + 2

    def normalize(self):
        self.views += 1

    monkeypatch.setattr(Article, "clean", normalize)
    with pytest.raises(NovaValidationError, match="expression_changed"):
        row.save()
    assert row.views is expression
    assert articles.get().views == 3


def test_primary_key_cannot_be_reassigned_with_an_expression(articles):
    row = articles.create(title="A", body="B", views=1)
    row.pk = F("pk") + 1
    with pytest.raises(NovaValidationError, match="unsupported_expression"):
        row.save()
    assert articles.count() == 1


if connection.vendor == "postgresql":
    # PostgreSQL row locks serialize concurrent increments. SQLite does not
    # implement SELECT FOR UPDATE and can reject concurrent writers outright.
    @pytest.mark.django_db(transaction=True)
    def test_postgres_concurrent_expression_saves_both_increment():
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        pk = Article.objects.create(title="A", body="B", views=3).pk
        ready = Barrier(2, timeout=10)

        def increment():
            try:
                item = Article.objects.get(pk=pk)
                item.views = F("views") + 1
                ready.wait()
                item.save(update_fields=["views"])
                return item.views
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            changes = [pool.submit(increment) for _ in range(2)]
            assert sorted(f.result(timeout=20) for f in changes) == [4, 5]
        assert Article.objects.get(pk=pk).views == 5
