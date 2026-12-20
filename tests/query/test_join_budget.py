"""Wide, finite relation trees must stay loadable on SQLite."""

from itertools import product

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import create_model

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("depth", [5, 6])
@isolate_apps()
def test_wide_sibling_tree_keeps_every_branch(depth, django_assert_num_queries):
    schema = create_model("Leaf", name=(str, ...))
    for level in range(1, depth + 1):
        schema = create_model(
            f"Generation{level}",
            name=(str, ...),
            mother=(schema | None, None),
            father=(schema | None, None),
        )

    class Person(NovaModel):
        name = models.CharField(max_length=40)
        mother = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="+")
        father = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    with connection.schema_editor() as ddl:
        ddl.create_model(Person)
    try:
        mother = father = None
        for level in range(depth + 1):
            mother, father = Person.objects.bulk_create(
                [
                    Person(name=f"{side}-{level}", mother=mother, father=father)
                    for side in ("mother", "father")
                ]
            )

        query = Person.objects.filter(pk=mother.pk).auto()
        row = query.get()
        assert str(query.query).count(" JOIN ") <= 63
        if depth == 5:
            assert not query._prefetch_related_lookups
        else:
            assert query._prefetch_related_lookups

        with django_assert_num_queries(0):
            tree = row.to_pydantic()
        for path in product(("mother", "father"), repeat=depth):
            node = tree
            for offset, side in enumerate(path, 1):
                node = getattr(node, side)
                assert node.name == f"{side}-{depth - offset}"

        async def load_and_render():
            (fresh,) = await Person.async_objects.filter(pk=mother.pk).aauto().alist()
            return fresh.to_pydantic()

        assert async_to_sync(load_and_render)() == tree
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Person)
