"""Wide, finite relation trees must stay loadable on SQLite."""

from itertools import product

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import create_model

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from tests.query.projection import bounded_projection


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

        with bounded_projection(63):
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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("inherited", [True, False], ids=["parent-tables", "wide-columns"])
@isolate_apps()
def test_budget_counts_physical_tables_and_selected_columns(inherited, django_assert_num_queries):
    schema = create_model("Leaf", name=(str, ...))
    for level in range(5):
        schema = create_model(
            f"Branch{level}",
            name=(str, ...),
            left=(schema | None, None),
            right=(schema | None, None),
        )

    class Stem(NovaModel):
        name = models.CharField(max_length=40)

        class Meta:
            app_label = "tests"
            abstract = not inherited

    class Branch(Stem):
        left = models.ForeignKey(
            "self", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
        )
        right = models.ForeignKey(
            "self", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
        )
        _nova_config = NovaConfig(pydantic_schema=schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    if not inherited:
        for index in range(29):
            Branch.add_to_class(f"column_{index}", models.IntegerField(default=0))
    with connection.schema_editor() as ddl:
        if inherited:
            ddl.create_model(Stem)
        ddl.create_model(Branch)
    try:
        node = None
        for level in range(6):
            node = Branch.objects.create(name=str(level), left=node, right=node)

        def verify(row):
            tree = row.to_pydantic()
            for path in product(("left", "right"), repeat=5):
                leaf = tree
                for side in path:
                    leaf = getattr(leaf, side)
                assert leaf.name == "0"

        original = Branch.objects.filter(pk=node.pk)
        with django_assert_num_queries(0), bounded_projection(63):
            query = original.auto()
        row = query.get()
        assert str(query.query).count(" JOIN ") <= 63
        assert len(query.query.clone().get_compiler(query.db).get_select()[0]) <= 2000
        assert query._prefetch_related_lookups
        assert not original.query.select_related
        with django_assert_num_queries(0):
            verify(row)

        if not inherited:
            # The same wide model fits in one query under a narrow projection.
            columns = [
                "__".join((*path, "name"))
                for depth in range(6)
                for path in product(("left", "right"), repeat=depth)
            ]
            with django_assert_num_queries(1):
                verify(original.only(*columns).auto().get())

        async def load_and_check():
            (fresh,) = await Branch.async_objects.filter(pk=node.pk).aauto().alist()
            verify(fresh)

        async_to_sync(load_and_check)()
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Branch)
            if inherited:
                ddl.delete_model(Stem)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("ordering", ["default", "explicit"])
@isolate_apps()
def test_ordering_join_counts_toward_table_limit(ordering, django_assert_num_queries):
    leaf = create_model("LabelSchema", name=(str, ...))
    schema = create_model(
        "LabelsSchema", **{f"label_{index}": (leaf | None, None) for index in range(63)}
    )

    class Label(NovaModel):
        name = models.CharField(max_length=32)

        class Meta:
            app_label = "tests"

    class Labels(NovaModel):
        _nova_config = NovaConfig(pydantic_schema=schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"
            ordering = ["label_63__name"]

    for index in range(64):
        Labels.add_to_class(
            f"label_{index}",
            models.ForeignKey(Label, null=True, on_delete=models.SET_NULL, related_name="+"),
        )

    with connection.schema_editor() as ddl:
        ddl.create_model(Label)
        ddl.create_model(Labels)
    try:
        first, last = Label.objects.bulk_create([Label(name="A"), Label(name="Z")])
        Labels.objects.bulk_create(
            [Labels(**{f"label_{i}": name for i in range(64)}) for name in [last, first]]
        )

        def ordered(manager):
            return manager.all() if ordering == "default" else manager.order_by("-label_63__name")

        def verify(rows):
            expected = ["A", "Z"] if ordering == "default" else ["Z", "A"]
            for index in range(63):
                assert [getattr(row, f"label_{index}").name for row in rows] == expected

        with django_assert_num_queries(0), bounded_projection(63):
            query = ordered(Labels.objects).auto()
        rows = list(query)
        assert str(query.query).count(" JOIN ") == 63
        with django_assert_num_queries(0):
            verify(rows)

        async def load_and_check():
            verify(await ordered(Labels.async_objects).aauto().alist())

        async_to_sync(load_and_check)()
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Labels)
            ddl.delete_model(Label)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("filtered", [False, True], ids=["schema-limit", "sql-limit"])
@isolate_apps()
def test_overflow_retains_foreign_keys_and_related_projections(filtered, django_assert_num_queries):
    count = 63 if filtered else 64
    paths = [f"label_{i:02}" for i in range(count)]
    leaf = create_model("LabelSchema", name=(str, ...))
    schema = create_model("LabelsSchema", **{key: (leaf, ...) for key in paths})

    class Label(NovaModel):
        name = models.CharField(max_length=32)
        code = models.CharField(max_length=32, unique=True)
        extra = models.TextField()

        class Meta:
            app_label = "tests"

    class Labels(NovaModel):
        _nova_config = NovaConfig(pydantic_schema=schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    for key in [*paths, "other"]:
        Labels.add_to_class(
            key,
            models.ForeignKey(Label, to_field="code", on_delete=models.CASCADE, related_name="+"),
        )

    def query(manager, method):
        qs = manager.filter(other__name="A") if filtered else manager.all()
        if method == "defer":
            return qs.defer(paths[-1] + "__extra")
        if method == "only":
            return qs.only(paths[-1] + "_id__name")
        return qs.only("id")

    def check(rows, method):
        assert len(rows) == 3
        for row in rows:
            label = getattr(row, paths[-1])
            assert label.name == "A"
            assert label.get_deferred_fields() == (set() if method == "id" else {"extra"})
            assert getattr(row.to_pydantic(), paths[-1]).name == "A"

    async def read(method):
        check(await query(Labels.async_objects, method).aauto().alist(), method)

    with connection.schema_editor() as ddl:
        ddl.create_model(Label)
        ddl.create_model(Labels)
    try:
        (label,) = Label.objects.bulk_create([Label(name="A", code="key", extra="large")])
        Labels.objects.bulk_create(
            [Labels(other=label, **dict.fromkeys(paths, label)) for _ in range(3)]
        )
        for method in ("id", "only", "defer"):
            with django_assert_num_queries(0), bounded_projection(63):
                planned = query(Labels.objects, method).auto()
            with django_assert_num_queries(2):
                rows = list(planned)
            with django_assert_num_queries(0):
                check(rows, method)
            with django_assert_num_queries(2):
                async_to_sync(read)(method)
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Labels)
            ddl.delete_model(Label)
