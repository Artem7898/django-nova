"""Integer key policy follows wrappers and parent links without retyping other keys."""

from uuid import UUID

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError as DRFValidationError

from nova import NovaConfig, NovaModel, TypedField
from nova.ecosystem import to_drf_serializer
from nova.ecosystem._import_export import IntegerManyToManyWidget
from tests.models import TagSchema


class Input(BaseModel):
    title: str
    tags: list[TagSchema] = Field(default_factory=list)


@pytest.fixture
def labeled_story(transactional_db, request):
    with isolate_apps("tests"):

        class Key(models.Model):
            class Meta:
                app_label = "tests"

        class Label(models.Model):
            if request.param == "parent":
                key = models.OneToOneField(Key, on_delete=models.CASCADE, primary_key=True)
            elif request.param == "typed":
                key = TypedField(models.IntegerField(primary_key=True))
            elif request.param == "uuid":
                key = models.UUIDField(primary_key=True)
            else:
                key = models.CharField(max_length=50, primary_key=True)
            name = models.CharField(max_length=50, default="Label")

            class Meta:
                app_label = "tests"

        class Story(NovaModel):
            title = models.CharField(max_length=50)
            tags = models.ManyToManyField(Label)
            _nova_config = NovaConfig(pydantic_schema=Input)

            class Meta:
                app_label = "tests"

        with connection.schema_editor() as editor:
            for model in (Key, Label, Story):
                editor.create_model(model)
        try:
            story = Story.objects.create(title="Before")
            for pk in (1, 7):
                Key.objects.create(pk=pk)
                Label.objects.create(pk=pk)
            story.tags.add(7)
            yield story, Label
        finally:
            with connection.schema_editor() as editor:
                for model in (Story, Label, Key):
                    editor.delete_model(model)


@pytest.mark.parametrize("labeled_story", ["typed", "parent"], indirect=True)
def test_integer_pk_guard_follows_wrapped_keys(labeled_story):
    story, _ = labeled_story
    serializer_class = to_drf_serializer(type(story))
    patch = serializer_class(story, data={"title": "After", "tags": [1.5]}, partial=True)
    assert not patch.is_valid()
    assert "tags" in patch.errors
    override = serializer_class(story, data={"title": "After"}, partial=True)
    override.is_valid(raise_exception=True)
    with pytest.raises(DRFValidationError):
        override.save(tags=[1.5])
    story.refresh_from_db()
    assert story.title == "Before"
    assert story.tags.get().pk == 7
    override.save(tags=[" +001 "])
    assert story.tags.get().pk == 1


@pytest.mark.parametrize("labeled_story", ["typed", "parent"], indirect=True)
def test_integer_widget_follows_wrapped_keys(labeled_story):
    _, label = labeled_story
    widget = IntegerManyToManyWidget(label)
    with pytest.raises(ValidationError):
        widget.clean(1.5)
    assert widget.clean(" +001 ").get().pk == 1


@pytest.mark.parametrize(
    ("labeled_story", "key"), [("text", "1.5"), ("uuid", UUID(int=123))], indirect=["labeled_story"]
)
def test_non_integer_pk_keeps_its_identity(labeled_story, key):
    story, label = labeled_story
    label.objects.create(pk=key)
    serializer_class = to_drf_serializer(type(story))
    patch = serializer_class(story, data={"tags": [str(key)]}, partial=True)
    patch.is_valid(raise_exception=True)
    patch.save()
    assert story.tags.get().pk == key


@pytest.mark.parametrize("labeled_story", ["uuid"], indirect=True)
def test_instance_override_keeps_uuid_conversion_with_django(labeled_story):
    story, label = labeled_story
    key = UUID(int=123)
    (item,) = label.objects.bulk_create([label(pk=str(key))])
    serializer = to_drf_serializer(type(story))(story, data={}, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save(tags=[item])
    assert story.tags.get().pk == key
    assert item.pk == str(key)
