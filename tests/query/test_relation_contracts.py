"""Regression coverage for automatic joins, projections and prefetch selection."""

from contextlib import contextmanager

import pytest
from django.db import connection, models
from django.test import override_settings
from django.test.utils import isolate_apps
from pydantic import BaseModel, create_model

from nova import NovaConfig, NovaModel
from nova.query import QueryPlan, build_query_plan


@contextmanager
def tables(*model_classes):
    with connection.schema_editor() as schema:
        for model in model_classes:
            schema.create_model(model)
    try:
        yield
    finally:
        with connection.schema_editor() as schema:
            for model in reversed(model_classes):
                schema.delete_model(model)


@pytest.mark.django_db(transaction=True)
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
@isolate_apps("tests")
def test_prefetch_filters_children_but_keeps_their_referenced_rows(django_assert_num_queries):
    class Visible(models.Manager):
        def get_queryset(self):
            return super().get_queryset().filter(visible=True)

    class Group(NovaModel):
        class Meta:
            app_label = "tests"

    class Guest(models.Model):
        visible = models.BooleanField()
        objects = Visible()

        class Meta:
            app_label = "tests"

    class Entry(models.Model):
        visible = models.BooleanField()
        guest = models.ForeignKey(Guest, on_delete=models.CASCADE)
        group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name="entries")
        objects = Visible()

        class Meta:
            app_label = "tests"

    class Note(models.Model):
        group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name="notes")

        class Meta:
            app_label = "tests"

    with tables(Group, Guest, Entry, Note):
        group = Group.objects.create()
        guest = Guest.objects.create(visible=False)
        one = Entry.objects.create(group=group, visible=True, guest=guest)
        Entry.objects.create(group=group, visible=False, guest=guest)
        note = Note.objects.create(group=group)
        plan = QueryPlan(prefetch_related=["entries__guest"])
        row = Group.objects.using("default").prefetch_related("notes").apply_plan(plan).get()
        with django_assert_num_queries(0):
            assert list(row.notes.all()) == [note]
            assert [(e.pk, e.guest.pk) for e in row.entries.all()] == [(one.pk, guest.pk)]


@pytest.mark.django_db(transaction=True)
@isolate_apps("tests")
def test_custom_prefetch_and_independent_join_keep_connectors(django_assert_num_queries):
    class Person(models.Model):
        name = models.CharField(max_length=50)

        class Meta:
            app_label = "tests"

    class Pair(NovaModel):
        first = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
        last = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
        label = models.CharField(max_length=40)

        class Meta:
            app_label = "tests"

    with tables(Person, Pair):
        first = Person.objects.create(name="one")
        last = Person.objects.create(name="two")
        Pair.objects.create(first=first, last=last, label="pair")
        special = Person.objects.annotate(marker=models.Value("selected"))
        plan = QueryPlan(select_related=["first", "last"], only=["label"])
        with django_assert_num_queries(2):
            row = (
                Pair.objects.prefetch_related(models.Prefetch("first", queryset=special))
                .apply_plan(plan)
                .get()
            )
            assert row.first.marker == "selected"
            assert (row.first.name, row.last.name) == ("one", "two")


@isolate_apps("tests")
def test_budget_counts_all_prefixes_in_three_level_sibling_paths():
    class Leaf(BaseModel):
        value: int

    class Second(BaseModel):
        leaf: Leaf

    class First(BaseModel):
        second: Second

    class Node(models.Model):
        value = models.IntegerField()
        leaf = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="+")
        second = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="+")

        class Meta:
            app_label = "tests"

    keys = [f"k{i:02d}" for i in range(22)]
    schema = create_model("AllBranches", **{key: (First, ...) for key in keys})

    class Root(NovaModel):
        _nova_config = NovaConfig(pydantic_schema=schema)

        class Meta:
            app_label = "tests"

    for name in keys:
        Root.add_to_class(name, models.ForeignKey(Node, on_delete=models.CASCADE, related_name="+"))
    plan = build_query_plan(Root)
    sql = str(Root.objects.all().apply_plan(plan).query)
    assert sql.count(" JOIN ") == 63
    assert len(plan.prefetch_related) == 3
    assert {key + "__second__leaf" for key in keys} <= set(
        plan.select_related + plan.prefetch_related
    )


@isolate_apps("tests")
def test_reverse_accessors_with_different_connecting_fields():
    class Item(BaseModel):
        pk: int

    class Schema(BaseModel):
        z_members: list[Item]

    class Group(NovaModel):
        code = models.CharField(max_length=50, unique=True)
        spare = models.CharField(max_length=50, unique=True)
        _nova_config = NovaConfig(pydantic_schema=Schema)

        class Meta:
            app_label = "tests"

    class Membership(models.Model):
        old = models.ForeignKey(
            Group,
            on_delete=models.CASCADE,
            related_name="a_members",
            related_query_name="old_lookup",
            to_field="spare",
        )
        current = models.ForeignKey(
            Group,
            on_delete=models.CASCADE,
            related_name="z_members",
            related_query_name="current_lookup",
            to_field="code",
        )

        class Meta:
            app_label = "tests"

    plan = build_query_plan(Group)
    assert plan.prefetch_related == ["z_members"]
    assert "code" not in plan.defer
    assert "spare" in plan.defer


@pytest.mark.django_db(transaction=True)
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
@isolate_apps("tests")
def test_prefetch_follows_explicit_to_attr_without_queries(django_assert_num_queries):
    class Album(NovaModel):
        class Meta:
            app_label = "tests"

    class Artist(models.Model):
        name = models.CharField(max_length=64)

        class Meta:
            app_label = "tests"

    class Song(models.Model):
        album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="songs")
        artist = models.ForeignKey(Artist, on_delete=models.CASCADE)

        class Meta:
            app_label = "tests"

    with tables(Album, Artist, Song):
        album = Album.objects.create()
        artist = Artist.objects.create(name="Nova")
        Song.objects.create(album=album, artist=artist)
        custom = models.Prefetch(
            "songs", queryset=Song.objects.using("default"), to_attr="playlist"
        )
        query = Album.objects.using("default").prefetch_related(custom)
        row = query.apply_plan(QueryPlan(prefetch_related=["playlist__artist"])).get()
        with django_assert_num_queries(0):
            assert [song.artist.name for song in row.playlist] == ["Nova"]


@isolate_apps("tests")
def test_single_relation_after_scalar_in_union_is_still_loaded():
    class AuthorInfo(BaseModel):
        name: str

    class BookInfo(BaseModel):
        author: str | AuthorInfo

    class Author(models.Model):
        name = models.CharField(max_length=50)

        class Meta:
            app_label = "tests"

    class Book(NovaModel):
        author = models.ForeignKey(Author, on_delete=models.CASCADE)
        _nova_config = NovaConfig(pydantic_schema=BookInfo)

        class Meta:
            app_label = "tests"

    assert build_query_plan(Book).select_related == ["author"]


@isolate_apps("tests")
def test_join_budget_includes_filter_on_an_independent_table():
    class Label(models.Model):
        text = models.CharField(max_length=50)

        class Meta:
            app_label = "tests"

    class Record(NovaModel):
        class Meta:
            app_label = "tests"

    keys = [f"label_{i:02d}" for i in range(64)]
    for key in keys:
        Record.add_to_class(
            key, models.ForeignKey(Label, on_delete=models.CASCADE, related_name="+")
        )
    query = Record.objects.filter(label_63__text="Nova")
    bounded = query.apply_plan(QueryPlan(select_related=keys[:63]))
    assert str(bounded.query).count(" JOIN ") <= 63
    assert str(bounded.query).count(" JOIN ") + len(bounded._prefetch_related_lookups) == 64


@isolate_apps("tests")
def test_reverse_one_to_one_join_accepts_explicit_query_name():
    class ProfileInfo(BaseModel):
        name: str

    class AuthorInfo(BaseModel):
        profile: ProfileInfo

    class Author(NovaModel):
        _nova_config = NovaConfig(pydantic_schema=AuthorInfo)

        class Meta:
            app_label = "tests"

    class Profile(models.Model):
        author = models.OneToOneField(
            Author, on_delete=models.CASCADE, related_name="bio", related_query_name="profile"
        )
        name = models.CharField(max_length=50)

        class Meta:
            app_label = "tests"

    plan = build_query_plan(Author)
    assert plan.select_related == ["profile"]
    assert str(Author.objects.all().apply_plan(plan).query).count(" JOIN ") == 1
