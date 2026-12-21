"""Django prefetch uses instance descriptors even when ORM filters use another name."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, Field, create_model

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from nova.core.exceptions import NovaConfigurationError
from nova.query import build_query_plan


class MemberSchema(BaseModel):
    name: str


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("target", [None, "name"])
@pytest.mark.parametrize(
    ("options", "accessor", "query_name"),
    [
        ({}, "member_set", "member"),
        (
            {"related_name": "memberships", "related_query_name": "membership"},
            "memberships",
            "membership",
        ),
    ],
)
@isolate_apps("tests")
def test_optional_reverse_manager_uses_accessor(
    options, accessor, query_name, target, django_assert_num_queries
):
    def config(field_name):
        schema = create_model("Members", **{field_name: (list[MemberSchema] | None, None)})
        return NovaConfig(pydantic_schema=schema)

    class Group(NovaModel):
        name = models.CharField(max_length=40, unique=True)
        _nova_config = config(accessor)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    class Member(NovaModel):
        name = models.CharField(max_length=40)
        group = models.ForeignKey(Group, to_field=target, on_delete=models.CASCADE, **options)

        class Meta:
            app_label = "tests"

    with connection.schema_editor() as ddl:
        ddl.create_model(Group)
        ddl.create_model(Member)
    try:
        groups = Group.objects.bulk_create([Group(name="A"), Group(name="B")])
        Member.objects.bulk_create([Member(name=g.name, group=g) for g in groups])

        def names(rows):
            return [[member.name for member in getattr(group, accessor).all()] for group in rows]

        assert build_query_plan(Group).prefetch_related == [accessor]
        with django_assert_num_queries(2):
            rows = list(Group.objects.order_by("pk").auto())
        with django_assert_num_queries(0):
            assert names(rows) == [["A"], ["B"]]

        async def read():
            return names(await Group.async_objects.order_by("pk").aauto().alist())

        assert async_to_sync(read)() == [["A"], ["B"]]
        assert Group.objects.filter(**{f"{query_name}__name": "A"}).get().pk == groups[0].pk
        Group._nova_config = config(query_name)
        with pytest.raises(NovaConfigurationError, match=f"relation '{query_name}'"):
            build_query_plan(Group)
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Member)
            ddl.delete_model(Group)


@pytest.mark.django_db(transaction=True)
@isolate_apps("tests")
def test_reverse_one_to_one_joins_by_query_name_and_serializes_by_accessor(
    django_assert_num_queries,
):
    class Biography(BaseModel):
        name: str = Field(validation_alias="display")

    class PersonSchema(BaseModel):
        bio: Biography | None

    class Person(NovaModel):
        _nova_config = NovaConfig(pydantic_schema=PersonSchema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    class PersonProfile(NovaModel):
        person = models.OneToOneField(
            Person, related_name="bio", related_query_name="profile", on_delete=models.CASCADE
        )
        name = models.CharField(max_length=32)
        notes = models.TextField()

        class Meta:
            app_label = "tests"

    class InvitationSchema(BaseModel):
        guest: PersonSchema

    class Invitation(NovaModel):
        guest = models.ForeignKey(Person, on_delete=models.CASCADE)
        _nova_config = NovaConfig(pydantic_schema=InvitationSchema)

        class Meta:
            app_label = "tests"

    def verify(rows):
        first, second = rows
        assert first.bio.name == "Ada"
        assert first.to_dict() == {"bio": {"name": "Ada"}}
        assert first.to_pydantic().bio.name == "Ada"
        assert second.to_pydantic().bio is None

    async def read():
        verify(await Person.async_objects.order_by("pk").aauto().alist())

    with connection.schema_editor() as ddl:
        ddl.create_model(Person)
        ddl.create_model(PersonProfile)
        ddl.create_model(Invitation)
    try:
        first, _ = Person.objects.bulk_create([Person(), Person()])
        PersonProfile.objects.bulk_create(
            [PersonProfile(person=first, name="Ada", notes="private")]
        )
        assert build_query_plan(Person).select_related == ["profile"]
        Invitation.objects.bulk_create([Invitation(guest=first)])
        assert build_query_plan(Invitation).select_related == ["guest__profile"]
        with django_assert_num_queries(1):
            invitation = Invitation.objects.all().auto().get()
            assert invitation.to_pydantic().guest.bio.name == "Ada"

        qs = Person.objects.order_by("pk")
        with django_assert_num_queries(1):
            rows = list(qs.only("bio__name").auto())
        with django_assert_num_queries(0):
            verify(rows)
            assert "notes" in rows[0].bio.get_deferred_fields()
        with django_assert_num_queries(1):
            async_to_sync(read)()
        with django_assert_num_queries(1):
            verify(list(qs.only("bio").auto()))

        custom = models.Prefetch("bio", queryset=PersonProfile.objects.defer("notes"))
        with django_assert_num_queries(2):
            rows = list(qs.prefetch_related(custom).auto())
        with django_assert_num_queries(0):
            verify(rows)
            assert "notes" in rows[0].bio.get_deferred_fields()
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Invitation)
            ddl.delete_model(PersonProfile)
            ddl.delete_model(Person)
