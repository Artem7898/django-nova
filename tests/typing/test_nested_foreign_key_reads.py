"""A persisted nested target can satisfy a standard foreign-key existence check."""

from typing import Literal

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from tests.models import Author, Post

pytestmark = pytest.mark.django_db


class ActiveAuthor(BaseModel):
    name: Literal["active"]


class Submission(BaseModel):
    author: ActiveAuthor


@pytest.mark.parametrize("preloaded", [False, True])
def test_nested_foreign_key_save_reads_target_only_once(preloaded):
    owner = Author.objects.create(name="active")
    post = Post.objects.create(author=owner, title="first", body="body")
    rows = Post.objects.select_related("author") if preloaded else Post.objects.all()
    item = rows.get(pk=post.pk)
    item.title = "second"

    with CaptureQueriesContext(connection) as queries:
        item.save()

    assert [q["sql"].split()[0] for q in queries] == ["SELECT", "UPDATE"]
    assert Author._meta.db_table in queries[0]["sql"]
    assert Post.objects.get(pk=item.pk).title == "second"


def test_nested_save_rechecks_writer_after_the_preceding_success(monkeypatch):
    monkeypatch.setattr(Post, "_nova_config", NovaConfig(pydantic_schema=Submission))
    owner = Author.objects.create(name="active")
    post = Post.objects.create(author=owner, title="first", body="body")
    item = Post.objects.select_related("author").get(pk=post.pk)
    item.save()
    Author.objects.filter(pk=owner.pk).update(name="blocked")
    assert item.author.name == "active"
    item.title = "second"
    with pytest.raises(NovaValidationError) as error:
        item.save()
    assert error.value.details == {"author": "literal_error"}
    assert Post.objects.get(pk=post.pk).title == "first"


def test_missing_nested_foreign_key_does_not_reuse_an_assigned_owner():
    owner = Author.objects.create(name="active")
    post = Post(author=owner, title="first", body="body")
    Author.objects.filter(pk=owner.pk).delete()
    with pytest.raises(NovaValidationError):
        post.save()
    assert not Post.objects.exists()


def reject_reserved(value):
    if value == "reserved":
        raise ValidationError("Reserved author", code="invalid_choice")


class SubmissionAccount(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=40)
    active = models.BooleanField(default=True)

    class Meta:
        app_label = "tests"


class AccountSubmission(NovaModel):
    author = models.ForeignKey(
        SubmissionAccount, to_field="code", on_delete=models.CASCADE, validators=[reject_reserved]
    )
    _nova_config = NovaConfig(pydantic_schema=Submission)

    class Meta:
        app_label = "tests"


def test_nested_to_field_reuses_the_correct_column_and_preserves_validators():
    author = SubmissionAccount.objects.create(code="allowed", name="active")
    with CaptureQueriesContext(connection) as queries:
        item = AccountSubmission.objects.create(author=author)
    assert [q["sql"].split()[0] for q in queries] == ["SELECT", "INSERT"]

    item.author = SubmissionAccount.objects.create(code="reserved", name="active")
    with pytest.raises(NovaValidationError) as error:
        item.save()
    assert error.value.details == {"author": "invalid_choice"}
    assert AccountSubmission.objects.get().author_id == "allowed"


def test_nested_lookup_does_not_bypass_limit_choices_to(monkeypatch):
    owner = SubmissionAccount.objects.create(code="owner", name="active")
    field = AccountSubmission._meta.get_field("author")
    monkeypatch.setattr(field.remote_field, "limit_choices_to", lambda: {"active": True})
    item = AccountSubmission.objects.create(author=owner)
    SubmissionAccount.objects.filter(pk=owner.pk).update(active=False)
    with pytest.raises(NovaValidationError) as error:
        item.save()
    assert error.value.details == {"author": "invalid"}


def test_changed_reference_requires_its_own_existence_check(monkeypatch):
    owner = Author.objects.create(name="active")
    post = Post(author=owner, title="first", body="body")
    project = post.to_pydantic

    def replace_after_projection():
        dto = project()
        post.author_id = owner.pk + 1
        return dto

    monkeypatch.setattr(post, "to_pydantic", replace_after_projection)
    with pytest.raises(NovaValidationError) as error:
        post.save()
    assert error.value.details == {"author": "invalid"}
    assert not Post.objects.exists()
