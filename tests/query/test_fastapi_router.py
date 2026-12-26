"""Query contract tests for FastAPI schema compiler."""

from __future__ import annotations

from threading import get_ident

import pytest
from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created
from django.db.models.functions import Upper
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field

from nova import NovaConfig, NovaModel
from tests.models import GrantWithSecret, Lab, Tag, TagSchema

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from nova.ecosystem import to_fastapi_router  # noqa: E402
from tests.query.contracts import SchemaCompilerContract  # noqa: E402
from tests.query.fixtures import (  # noqa: E402
    grant_secret_expectation,
    lab_schema_expectation,
)

# ---------------------------------------------------------------------------
# Lab Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def asgi_connections(transactional_db):
    # FastAPI runs synchronous endpoints outside Django's request lifecycle.
    main_thread = get_ident()
    workers = []

    def remember(connection, **kwargs):
        if get_ident() != main_thread:
            connection.force_debug_cursor = True
            workers.append(connection)

    connection_created.connect(remember)
    try:
        yield workers
    finally:
        connection_created.disconnect(remember)
        for worker in workers:
            worker.inc_thread_sharing()
            try:
                # Close worker handles even on SQLite. The main connection keeps the DB alive.
                BaseDatabaseWrapper.close(worker)
            finally:
                worker.dec_thread_sharing()


@pytest.fixture()
def lab_client() -> TestClient:
    router = to_fastapi_router(Lab)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture()
def lab_contract() -> SchemaCompilerContract:
    # OpenAPI - проекция бизнес-схемы: PK нет (Философия №1)
    return SchemaCompilerContract(lab_schema_expectation("FastAPI: Lab", include_pk=False))


# ---------------------------------------------------------------------------
# Secret Field Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def secret_client() -> TestClient:
    router = to_fastapi_router(GrantWithSecret)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture()
def secret_contract() -> SchemaCompilerContract:
    return SchemaCompilerContract(
        grant_secret_expectation("FastAPI: GrantWithSecret", include_pk=False)
    )


# ---------------------------------------------------------------------------
# Lab Tests
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("asgi_connections")
def test_fastapi_lab_list_endpoint(lab_client: TestClient) -> None:
    empty = lab_client.get("/")
    assert empty.status_code == 200
    assert empty.json() == []

    Lab.objects.create(name="Quantum Lab", budget=5.25)
    response = lab_client.get("/")
    assert response.status_code == 200
    assert response.json() == [{"name": "Quantum Lab", "budget": 5.25}]


@pytest.mark.asyncio
@pytest.mark.usefixtures("asgi_connections")
async def test_fastapi_lab_create_valid() -> None:
    app = FastAPI()
    app.include_router(to_fastapi_router(Lab, prefix="/labs"))
    payload = {"name": "Quantum Lab", "budget": 0.0}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/labs/", json=payload)

    assert response.status_code == 201
    assert response.json() == payload
    saved = await Lab.objects.aget()
    assert (saved.name, saved.budget) == ("Quantum Lab", 0.0)


@pytest.mark.parametrize(
    ("payload", "field", "code"),
    [
        ({}, "name", "missing"),
        ({"name": "Quantum Lab", "budget": "invalid"}, "budget", "float_parsing"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_fastapi_invalid_body_does_not_write(lab_client, payload, field, code):
    response = lab_client.post("/", json=payload)
    assert response.status_code == 422
    assert any(
        error["loc"] == ["body", field] and error["type"] == code
        for error in response.json()["detail"]
    )
    assert not Lab.objects.exists()


def test_fastapi_save_failure_is_not_a_request_error(lab_client, monkeypatch):
    def fail_save(self):
        raise RuntimeError("write unavailable")

    monkeypatch.setattr(Lab, "save", fail_save)
    with pytest.raises(RuntimeError, match="write unavailable"):
        lab_client.post("/", json={"name": "Quantum Lab", "budget": 1.0})


def test_fastapi_requires_model_configuration():
    with pytest.raises(ValueError, match="object requires _nova_config"):
        to_fastapi_router(object)


@pytest.mark.django_db
def test_fastapi_lab_create_invalid_returns_422(lab_client: TestClient) -> None:
    response = lab_client.post("/", json={"name": "Quantum Lab", "budget": -1.0})
    assert response.status_code == 422


def test_fastapi_lab_openapi_projection(
    lab_client: TestClient,
    lab_contract: SchemaCompilerContract,
) -> None:
    response = lab_client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()
    assert "LabSchema" in spec["components"]["schemas"]
    component = spec["components"]["schemas"]["LabSchema"]
    lab_contract.check_projection(component["properties"].keys())


# ---------------------------------------------------------------------------
# Secret Field Tests
# ---------------------------------------------------------------------------


def test_fastapi_secret_field_hidden_from_openapi(
    secret_client: TestClient,
    secret_contract: SchemaCompilerContract,
) -> None:
    response = secret_client.get("/openapi.json")
    spec = response.json()
    assert "GrantSchema" in spec["components"]["schemas"]
    component = spec["components"]["schemas"]["GrantSchema"]
    secret_contract.check_projection(component["properties"].keys())
    assert "secret_note" not in component["properties"]


@pytest.mark.django_db
def test_fastapi_secret_create_rejects_short_title(secret_client: TestClient) -> None:
    response = secret_client.post("/", json={"title": "X", "budget": 100.0})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Edge Cases & Flags
# ---------------------------------------------------------------------------


def test_fastapi_model_without_schema_raises() -> None:
    from tests.models import Article

    with pytest.raises(ValueError, match="pydantic_schema"):
        to_fastapi_router(Article)


def test_fastapi_available_flag() -> None:
    from nova.ecosystem.fastapi import FASTAPI_AVAILABLE

    assert FASTAPI_AVAILABLE is True


class NewsEditorSchema(BaseModel):
    name: str


class NewsAuthorSchema(BaseModel):
    name: str
    editor: NewsEditorSchema


class NewsArticleSchema(BaseModel):
    title: str
    author: NewsAuthorSchema


class NewsEditor(NovaModel):
    name = models.CharField(max_length=100)

    class Meta:
        app_label = "tests"


class NewsAuthor(NovaModel):
    name = models.CharField(max_length=100)
    editor = models.ForeignKey(NewsEditor, on_delete=models.CASCADE, related_name="authors")
    _nova_config = NovaConfig(pydantic_schema=NewsAuthorSchema)

    class Meta:
        app_label = "tests"


class NewsBiography(NovaModel):
    name = models.CharField(max_length=100)
    legacy_editor = models.ForeignKey(NewsEditor, db_constraint=False, on_delete=models.DO_NOTHING)
    author = models.OneToOneField(
        NewsAuthor, on_delete=models.CASCADE, related_name="bio", related_query_name="profile"
    )

    class Meta:
        app_label = "tests"


class CreditManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().annotate(label=Upper("name"))


class NewsCredit(NovaModel):
    name = models.CharField(max_length=100)
    labels = CreditManager()

    class Meta:
        app_label = "tests"
        base_manager_name = "labels"


class NewsArticle(NovaModel):
    title = models.CharField(max_length=100)
    author = models.ForeignKey(NewsAuthor, on_delete=models.CASCADE, related_name="articles")
    tags = models.ManyToManyField(Tag, blank=True, related_name="+")
    credit = models.ForeignKey(NewsCredit, null=True, on_delete=models.SET_NULL)
    _nova_config = NovaConfig(pydantic_schema=NewsArticleSchema)

    class Meta:
        app_label = "tests"
        ordering = ["pk"]


def seed_newsroom():
    editor = NewsEditor.objects.create(name="Editor")
    authors = NewsAuthor.objects.bulk_create(
        [NewsAuthor(name=f"Author {i}", editor=editor) for i in range(30)]
    )
    return NewsArticle.objects.bulk_create(
        [NewsArticle(title=f"Article {i}", author=author) for i, author in enumerate(authors)]
    )


def newsroom_response():
    return [
        {"title": f"Article {i}", "author": {"name": f"Author {i}", "editor": {"name": "Editor"}}}
        for i in range(30)
    ]


@pytest.mark.django_db
def test_nested_list_query_baselines(django_assert_num_queries):
    seed_newsroom()
    expected = newsroom_response()
    rows = NewsArticle.objects.order_by("pk")
    for queryset, count in ((rows, 61), (rows.select_related("author"), 31), (rows.auto(), 1)):
        with django_assert_num_queries(count):
            assert [row.to_pydantic().model_dump() for row in queryset] == expected


def get_list(model, workers, expected_queries):
    app = FastAPI()
    app.include_router(to_fastapi_router(model))
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    # The sync endpoint runs on an ASGI worker, not on the test connection.
    queries = [query for worker in workers for query in worker.queries]
    assert len(queries) == expected_queries
    assert all(query["sql"].lstrip("(").startswith("SELECT ") for query in queries)
    return response.json()


def test_nested_fastapi_list_joins_author_and_editor(asgi_connections):
    seed_newsroom()
    assert get_list(NewsArticle, asgi_connections, 1) == newsroom_response()


def test_fastapi_joins_optional_reverse_one_to_one_by_query_name(asgi_connections, monkeypatch):
    class AuthorCard(NewsAuthorSchema):
        bio: NewsEditorSchema | None

    articles = seed_newsroom()
    NewsBiography.objects.create(
        name="First", author=articles[0].author, legacy_editor=articles[0].author.editor
    )
    monkeypatch.setattr(NewsAuthor._nova_config, "pydantic_schema", AuthorCard)
    rows = get_list(NewsAuthor, asgi_connections, 1)
    assert len(rows) == 30
    assert {row["name"]: row["bio"] for row in rows} == {
        f"Author {i}": {"name": "First"} if i == 0 else None for i in range(30)
    }


def test_fastapi_does_not_prefetch_defaulted_collections(asgi_connections, monkeypatch):
    class ArticleExtras(NewsArticleSchema):
        tags: list[TagSchema] = Field(default_factory=list)
        suggestion: NewsEditorSchema | None = None

    articles = seed_newsroom()
    articles[0].tags.add(Tag.objects.create(name="stored"))
    monkeypatch.setattr(NewsArticle._nova_config, "pydantic_schema", ArticleExtras)
    assert get_list(NewsArticle, asgi_connections, 1) == [
        {**row, "tags": [], "suggestion": None} for row in newsroom_response()
    ]


def test_fastapi_does_not_prefetch_reverse_managers(asgi_connections, monkeypatch):
    class EditorExtras(NewsEditorSchema):
        authors: list[NewsAuthorSchema] = Field(default_factory=list)

    seed_newsroom()
    monkeypatch.setattr(NewsEditor, "_nova_config", NovaConfig(pydantic_schema=EditorExtras))
    assert get_list(NewsEditor, asgi_connections, 1) == [{"name": "Editor", "authors": []}]


def test_fastapi_preserves_manager_filters_and_custom_prefetch(asgi_connections, monkeypatch):
    seed_newsroom()
    rows = NewsArticle.objects.filter(title__in=["Article 0", "Article 1"]).order_by("-title")
    authors = NewsAuthor.objects.select_related("editor")
    source = rows.prefetch_related(models.Prefetch("author", queryset=authors))
    monkeypatch.setattr(NewsArticle.objects, "get_queryset", lambda: source)
    assert get_list(NewsArticle, asgi_connections, 2) == newsroom_response()[1::-1]
    assert not source.query.select_related


def test_fastapi_preserves_combined_querysets(asgi_connections, monkeypatch):
    seed_newsroom()
    first = NewsArticle.objects.filter(title="Article 0").order_by()
    last = NewsArticle.objects.filter(title="Article 29").order_by()
    source = first.union(last).order_by("pk")
    monkeypatch.setattr(NewsArticle.objects, "get_queryset", lambda: source)
    # Django prohibits adding select_related() to an existing UNION.
    assert get_list(NewsArticle, asgi_connections, 5) == newsroom_response()[::29]


def test_fastapi_mixed_reference_preserves_scalar_ids_without_joining(
    asgi_connections, monkeypatch
):
    class MixedReference(BaseModel):
        author: NewsAuthorSchema | int

    articles = seed_newsroom()
    monkeypatch.setattr(NewsArticle._nova_config, "pydantic_schema", MixedReference)
    assert get_list(NewsArticle, asgi_connections, 1) == [
        {"author": article.author_id} for article in articles
    ]
    assert " JOIN " not in asgi_connections[0].queries[0]["sql"]


@pytest.mark.django_db
@pytest.mark.parametrize("nested", [False, True])
def test_fastapi_does_not_hide_unconstrained_links(nested, django_assert_num_queries, monkeypatch):
    class LegacyBio(BaseModel):
        legacy_editor: NewsEditorSchema

    class PublicAuthor(BaseModel):
        bio: LegacyBio | None

    articles = seed_newsroom()
    NewsBiography.objects.bulk_create(
        [NewsBiography(name="First", author=articles[0].author, legacy_editor_id=0)]
    )
    model, schema = (NewsAuthor, PublicAuthor) if nested else (NewsBiography, LegacyBio)
    monkeypatch.setattr(model, "_nova_config", NovaConfig(pydantic_schema=schema))
    router = to_fastapi_router(model)
    endpoint = next(route.endpoint for route in router.routes if "GET" in route.methods)
    with django_assert_num_queries(2), pytest.raises(NewsEditor.DoesNotExist):
        endpoint()


def test_fastapi_keeps_annotations_from_related_base_manager(asgi_connections, monkeypatch):
    class Credit(BaseModel):
        label: str

    class ArticleCredit(BaseModel):
        credit: Credit | None

    articles = seed_newsroom()
    credit = NewsCredit.objects.create(name="writer")
    NewsArticle.objects.filter(pk=articles[0].pk).update(credit=credit)
    monkeypatch.setattr(NewsArticle._nova_config, "pydantic_schema", ArticleCredit)
    assert get_list(NewsArticle, asgi_connections, 2) == [
        {"credit": {"label": "WRITER"} if i == 0 else None} for i in range(30)
    ]


def test_fastapi_preserves_explicit_projection(asgi_connections, monkeypatch):
    seed_newsroom()
    source = NewsArticle.objects.only("title")
    monkeypatch.setattr(NewsArticle.objects, "get_queryset", lambda: source)
    assert get_list(NewsArticle, asgi_connections, 1) == newsroom_response()
    assert source.query.deferred_loading == ({"title"}, False)
