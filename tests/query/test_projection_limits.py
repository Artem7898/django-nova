"""Check the SQL budget without timing the planner or executing oversized queries."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from django.db import connections, models
from django.test.utils import isolate_apps

from nova.query import planner
from tests.query.projection import bounded_projection


@contextmanager
def projection_database(monkeypatch, vendor):
    """Compile with Django's normal compiler under the requested column budget."""
    alias = "projection_database"
    monkeypatch.setattr(planner, "connections", {alias: SimpleNamespace(vendor=vendor)})
    connections[alias] = connections["default"]
    try:
        yield alias
    finally:
        del connections[alias]


@isolate_apps()
def test_partial_join_search_is_bounded_and_keeps_the_largest_safe_prefix():
    class Target(models.Model):
        class Meta:
            app_label = "tests"

    paths = [f"key{i:02d}" for i in range(65)]
    fields = {key: models.ForeignKey(Target, on_delete=models.CASCADE) for key in paths}
    fields["__module__"] = __name__
    fields["Meta"] = type("Meta", (), {"app_label": "tests"})
    wide = type("Wide", (models.Model,), fields)
    requested = wide.objects.select_related(*reversed(paths))
    with bounded_projection(len(paths)):
        fitted, overflow = planner._fit_projection(requested, paths[::-1], False)
    assert set(fitted.query.select_related) == set(paths[:63])
    assert set(overflow) == set(paths[63:])
    assert set(requested.query.select_related) == set(paths)


@pytest.mark.parametrize(("vendor", "limit"), [("postgresql", 1664), ("sqlite", 2000)])
@pytest.mark.parametrize("excess", [0, 1])
@isolate_apps()
def test_projection_respects_the_selected_database_column_limit(vendor, limit, excess, monkeypatch):
    class Target(models.Model):
        class Meta:
            app_label = "tests"

    class Parent(models.Model):
        target = models.ForeignKey(Target, on_delete=models.CASCADE)

        class Meta:
            app_label = "tests"

    # Compile a real Django select for an explicit alias. Only the budget
    # varies with the simulated database type. The two model PKs and FK
    # account for three columns in the original join.
    with projection_database(monkeypatch, vendor) as alias:
        annotations = {f"extra{i}": models.Value(1) for i in range(limit + excess - 3)}
        requested = Parent.objects.using(alias).annotate(**annotations).select_related("target")
        with bounded_projection(1):
            fitted, overflow = planner._fit_projection(requested, ["target"], False)
        assert overflow == (["target"] if excess else [])
        assert bool(fitted.query.select_related) is (not excess)
        assert fitted.db == alias
        assert set(fitted.query.annotation_select) == set(annotations)


@isolate_apps()
def test_join_search_keeps_shallow_siblings_before_nested_paths():
    class Node(models.Model):
        parent = models.ForeignKey("self", on_delete=models.CASCADE)

        class Meta:
            app_label = "tests"

    roots = [f"branch_{i:02d}" for i in range(63)]
    fields = {key: models.ForeignKey(Node, on_delete=models.CASCADE) for key in roots}
    fields["__module__"] = __name__
    fields["Meta"] = type("Meta", (), {"app_label": "tests"})
    tree = type("Tree", (models.Model,), fields)
    paths = ["branch_00__parent", *roots[1:]]
    requested = tree.objects.select_related(*paths)
    with bounded_projection(len(paths)):
        fitted, overflow = planner._fit_projection(requested, paths, False)
    assert set(fitted.query.select_related) == set(roots)
    assert overflow == ["branch_00__parent"]


@pytest.mark.parametrize("extra", ["select", "ordering"])
@isolate_apps()
def test_projection_counts_extra_selects_and_distinct_ordering_columns(extra, monkeypatch):
    class Item(models.Model):
        value = models.IntegerField()

        class Meta:
            app_label = "tests"

    class Box(models.Model):
        item = models.ForeignKey(Item, on_delete=models.CASCADE)

        class Meta:
            app_label = "tests"

    # Two columns from Box and two from Item leave space for 1660 annotations.
    # A DISTINCT query has to select the ordering expression as well.
    with projection_database(monkeypatch, "postgresql") as alias:
        query = Box.objects.using(alias).select_related("item")
        query = query.annotate(**{f"a{i}": models.Value(i) for i in range(1660)})
        if extra == "select":
            query = query.extra(select={"constant": "1"})
        else:
            query = query.distinct().order_by(models.F("item__value") + 1)
        with bounded_projection(1):
            fitted, overflow = planner._fit_projection(query, ["item"], False)
        assert overflow == ["item"]
        compiler = fitted.query.clone().get_compiler(alias)
        hidden, _, _ = compiler.pre_sql_setup()
        assert len(compiler.select) + len(hidden) == 1663


@isolate_apps("tests")
def test_replacing_a_reverse_join_budgets_the_restored_parent_key(monkeypatch):
    class Author(models.Model):
        name = models.CharField(max_length=20)

        class Meta:
            app_label = "tests"

    class Article(models.Model):
        author = models.ForeignKey(Author, on_delete=models.CASCADE)
        slug = models.CharField(max_length=20, unique=True)

        class Meta:
            app_label = "tests"

    class Review(models.Model):
        article = models.OneToOneField(
            Article,
            to_field="slug",
            related_name="review",
            on_delete=models.CASCADE,
        )

        class Meta:
            app_label = "tests"

    # After dropping Review the root and Author occupy exactly four columns.
    # Matching Review needs slug as a fifth, so Author must move as well.
    with projection_database(monkeypatch, "postgresql") as alias:
        query = Article.objects.using(alias).defer("slug").select_related("author", "review")
        query = query.annotate(**{f"a{i}": models.Value(i) for i in range(1660)})
        with bounded_projection(2):
            fitted, overflow = planner._fit_projection(query, ["author", "review"], False)
        assert overflow == ["author", "review"]
        assert len(fitted.query.clone().get_compiler(alias).get_select()[0]) == 1663
