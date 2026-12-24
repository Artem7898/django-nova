"""Validated saves accept concrete values. QuerySet.update handles SQL expressions."""

import pytest
from django.db import connection
from django.db.models import F, Q, Value
from django.db.models.functions import Upper
from django.test.utils import CaptureQueriesContext

from nova import NovaConfig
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
        ("views", F("views") + 1),
        ("title", F("title")),
        ("title", Upper(F("title"))),
        ("title", Q(pk=1)),
    ],
)
def test_save_rejects_expressions_before_field_coercion(articles, field, expression, partial):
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
def test_update_or_create_rejects_expressions_without_writes(articles, exists, field):
    if exists:
        articles.create(pk=10, title="original", body="text", views=7)
    defaults = {"title": "changed", "views": 0, "body": "text"}
    defaults[field] = F("views") + 1 if field == "views" else F("title")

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
