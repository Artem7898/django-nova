"""Query contract tests for FastAPI schema compiler."""

from __future__ import annotations

from threading import get_ident

import pytest
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created
from httpx import ASGITransport, AsyncClient

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from nova.ecosystem import to_fastapi_router  # noqa: E402
from tests.models import GrantWithSecret, Lab  # noqa: E402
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
            workers.append(connection)

    connection_created.connect(remember)
    try:
        yield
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
