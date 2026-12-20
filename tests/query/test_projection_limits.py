"""Check the SQL budget without timing the planner or executing oversized queries."""

from types import SimpleNamespace

import pytest
from django.db import connections, models
from django.db.models.sql.compiler import SQLCompiler
from django.test.utils import isolate_apps

from nova.query import planner


@isolate_apps()
def test_partial_join_search_is_bounded_and_keeps_the_largest_safe_prefix(monkeypatch):
    class Target(models.Model):
        class Meta:
            app_label = "tests"

    paths = [f"key{i:02d}" for i in range(65)]
    fields = {key: models.ForeignKey(Target, on_delete=models.CASCADE) for key in paths}
    fields["__module__"] = __name__
    fields["Meta"] = type("Meta", (), {"app_label": "tests"})
    wide = type("Wide", (models.Model,), fields)
    requested = wide.objects.select_related(*reversed(paths))
    compile_select = SQLCompiler.pre_sql_setup
    probes = 0

    def bounded_compile(compiler, *args, **kwargs):
        nonlocal probes
        probes += 1
        # One probe for the original query, followed by a binary search.
        assert probes <= 1 + len(paths).bit_length(), "SQL projection search failed to converge"
        return compile_select(compiler, *args, **kwargs)

    monkeypatch.setattr(SQLCompiler, "pre_sql_setup", bounded_compile)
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
    alias = "projection_database"
    monkeypatch.setattr(planner, "connections", {alias: SimpleNamespace(vendor=vendor)})
    connections[alias] = connections["default"]
    try:
        annotations = {f"extra{i}": models.Value(1) for i in range(limit + excess - 3)}
        requested = Parent.objects.using(alias).annotate(**annotations).select_related("target")
        fitted, overflow = planner._fit_projection(requested, ["target"], False)
        assert overflow == (["target"] if excess else [])
        assert bool(fitted.query.select_related) is (not excess)
        assert fitted.db == alias
        assert set(fitted.query.annotation_select) == set(annotations)
    finally:
        del connections[alias]
