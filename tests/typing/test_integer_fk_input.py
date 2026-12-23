"""An integer FK must not be resolved to the truncated row."""

from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer
from tests.models import Author, Post


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["drf", "orm", "partial"])
@pytest.mark.parametrize("key", [1.5, Decimal("1.01"), True, "1.0"])
def test_reject_lossy_key_before_author_lookup(entry, key):
    Author.objects.create(pk=1, name="first")
    second = Author.objects.create(pk=9, name="second")
    post = Post.objects.create(title="article", body="body", author=second)

    with CaptureQueriesContext(connection) as queries:
        if entry == "drf":
            serializer = to_drf_serializer(Post)(post, data={"author": key}, partial=True)
            assert not serializer.is_valid()
            assert "author" in serializer.errors
        else:
            post.author_id = key
            with pytest.raises(NovaValidationError):
                post.save(update_fields=["author_id"] if entry == "partial" else None)

    assert not any(Author._meta.db_table in query["sql"] for query in queries)
    post.refresh_from_db()
    assert post.author_id == second.pk


@pytest.mark.django_db
@pytest.mark.parametrize("key", [1, " 1 ", 1.0, Decimal("1.0")])
def test_integral_foreign_key_still_resolves(key):
    Author.objects.create(pk=1, name="first")
    serializer = to_drf_serializer(Post)(data={"title": "article", "author": key})
    assert serializer.is_valid(), serializer.errors
    post = serializer.save(body="body")
    assert Post.objects.get(pk=post.pk).author_id == 1
