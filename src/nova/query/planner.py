"""Query Planner: analyzes Pydantic schemas and generates QueryPlans."""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from django.db import DEFAULT_DB_ALIAS, connections, router
from django.db.models import Prefetch
from pydantic import BaseModel

from nova.core.exceptions import NovaConfigurationError
from nova.query.relations import find_deep_relations, prefetch_field
from nova.typing.django import (
    get_concrete_fields,
    get_model_field,
    get_model_pk,
)

if TYPE_CHECKING:
    from django.db.models import Model
    from django.db.models.query import QuerySet

    from nova.typing.models import NovaModel


def _empty_str_list() -> list[str]:
    """Create a typed list factory for dataclass defaults."""
    return []


@dataclass(frozen=True)
class QueryPlan:
    """Immutable query optimization plan."""

    select_related: list[str] = field(default_factory=_empty_str_list)
    prefetch_related: list[str] = field(default_factory=_empty_str_list)
    defer: list[str] = field(default_factory=_empty_str_list)
    only: list[str] = field(default_factory=_empty_str_list)

    def is_empty(self) -> bool:
        """Return True when the plan contains no optimizations."""
        return not (self.select_related or self.prefetch_related or self.defer or self.only)

    def explain(self) -> dict[str, tuple[str, ...]]:
        """Return a stable representation of the query plan."""
        return {
            "select_related": tuple(self.select_related),
            "prefetch_related": tuple(self.prefetch_related),
            "only": tuple(self.only),
            "defer": tuple(self.defer),
        }

    def __str__(self) -> str:
        """Return a human-readable representation of the plan."""
        parts = [f"{key}={list(value)}" for key, value in self.explain().items() if value]

        return f"QueryPlan({', '.join(parts) or 'empty'})"


def _calculate_deferred_fields(
    model_class: type[NovaModel],
    schema: type[BaseModel],
) -> list[str]:
    """
    Calculate database columns that can safely be deferred.

    Foreign-key attnames and primary-key columns are always preserved.
    """
    needed_fields = set(schema.model_fields)

    # The primary key must never be deferred.
    try:
        pk_field = get_model_pk(model_class)
    except AttributeError as exc:
        raise NovaConfigurationError(
            f"Model {model_class.__name__} has no primary key.",
            setting=f"{model_class.__name__}._meta.pk",
        ) from exc

    needed_fields.add(pk_field.name)
    needed_fields.add(pk_field.attname)

    # Deferring either the relation name or its attname defers the same column.
    return sorted(
        name
        for name, model_field in get_concrete_fields(model_class)
        if not model_field.is_relation
        and name not in needed_fields
        and model_field.attname not in needed_fields
    )


def _relation_path(
    model: type[Model], path: str, *, mode: Literal["select", "prefetch", "projection"] = "select"
) -> str:
    """Translate single-valued paths between SQL names and instance accessors."""
    parts = path.split("__")
    for index, part in enumerate(parts):
        relation = get_model_field(model, part)
        if relation is None:
            relation = prefetch_field(model, part)
            if relation is None or not relation.one_to_one:
                break
        if not relation.is_relation or relation.related_model is None:
            break
        if hasattr(relation, "get_accessor_name"):
            parts[index] = relation.get_accessor_name() if mode == "prefetch" else relation.name
        elif mode != "projection" or index < len(parts) - 1:
            # Normalize intermediate FK storage names but keep the requested leaf.
            parts[index] = relation.name
        model = relation.related_model
    return "__".join(parts)


def _keep_join_columns(
    model: type[Model],
    joins: dict[str, Any],
    columns: set[str],
    deferred: bool,
    prefix: str = "",
) -> None:
    """Reconcile explicit Django projections with the combined select_related tree."""
    for name, nested in joins.items():
        relation = get_model_field(model, name)
        if relation is None:
            continue  # Django reports invalid user-supplied joins at compilation.
        path = prefix + name
        aliases = {path, prefix + getattr(relation, "attname", name)}
        has_projection = any(column.startswith(path + "__") for column in columns)
        if relation.one_to_one and hasattr(relation, "field"):
            # Reverse validation compares both sides of a to_field join.
            # An unprojected child already includes every concrete column.
            _keep_matching_keys(relation, columns, deferred, prefix=prefix)
            if deferred or has_projection:
                _keep_matching_keys(relation, columns, deferred, prefix=path + "__", target=True)
        if deferred:
            columns.difference_update(aliases)
        elif not has_projection and aliases.isdisjoint(columns):
            # Selecting the relation itself loads all its unprojected descendants.
            columns.add(path)
        if nested and has_projection:
            _keep_join_columns(relation.related_model, nested, columns, deferred, path + "__")


def _validate_relations_exist(
    model_class: type[NovaModel],
    hints: dict[str, list[str]],
) -> None:
    """Fail fast when a schema references a missing Django relation."""
    for strategy, paths in hints.items():
        resolve = prefetch_field if strategy == "prefetch" else get_model_field
        for path in paths:
            root = path.split("__", 1)[0]
            if resolve(model_class, root) is None:
                raise NovaConfigurationError(
                    f"Schema contract declares relation '{root}' missing on model "
                    f"{model_class.__name__}. Schema contract != ORM contract.",
                    setting=f"{model_class.__name__}._nova_config.pydantic_schema",
                )


def _parent_paths(paths: list[str]) -> set[str]:
    """Return the intermediate joins shared by one or more paths."""
    parents: set[str] = set()
    for path in paths:
        parent = path.rpartition("__")[0]
        while parent and parent not in parents:
            parents.add(parent)
            parent = parent.rpartition("__")[0]
    return parents


def _remove_redundant_paths(paths: list[str]) -> list[str]:
    """A deeper path already establishes each of its parent joins."""
    return sorted(set(paths) - _parent_paths(paths))


def _split_wide_joins(paths: list[str]) -> tuple[list[str], list[str]]:
    # SQLite allows 64 tables including the root. Count distinct prefixes,
    # since selecting a single deep path may require several joins.
    budget = 63
    joins = set(paths) | _parent_paths(paths)
    if len(joins) <= budget:
        return paths, []

    # Join shallow levels first. Django reuses already loaded prefixes when
    # prefetching the remaining paths, including siblings of the same type.
    ordered = sorted(joins, key=lambda path: (path.count("__"), path))
    selected = set(ordered[:budget])
    overflow = [path for path in paths if path not in selected]
    return _remove_redundant_paths(list(selected)), overflow


def _join_size(model: type[Model], joins: dict[str, Any]) -> tuple[int, int]:
    """Upper bound before projections, including concrete parent models."""
    tables = 1 + len(model._meta.get_parent_list())
    columns = len(model._meta.concrete_fields)
    for name, children in joins.items():
        field = get_model_field(model, name)
        if field is not None and field.related_model is not None:
            nested_tables, nested_columns = _join_size(field.related_model, children)
            tables += nested_tables
            columns += nested_columns
    return tables, columns


def _fit_projection[QS: QuerySet[Any]](
    queryset: QS, paths: list[str], original: dict[str, Any] | bool
) -> tuple[QS, list[str]]:
    """Move excess automatic paths to prefetch without discarding existing joins."""
    query = queryset.query
    if not isinstance(query.select_related, dict):
        return queryset, []
    # Keep common plans cheap. Only compile a copy when the full projection
    # could overflow. Compilation adds table aliases to the query object.
    tables, columns = _join_size(queryset.model, query.select_related)
    tables += max(0, query.count_active_tables() - 1)
    columns += len(query.annotation_select) + len(query.extra_select)
    # Ordering may introduce joins only when Django resolves ORDER BY,
    # including default related-model ordering and expression-based clauses.
    if tables <= 64 and columns <= 1664 and not queryset.ordered:
        return queryset, []

    alias = getattr(queryset, "_db", None) or DEFAULT_DB_ALIAS
    column_limit = 1664 if connections[alias].vendor == "postgresql" else 2000

    def fits(candidate: QS) -> bool:
        clone = candidate.query.clone()
        compiler = clone.get_compiler(using=alias)
        extra, _, _ = compiler.pre_sql_setup()
        return (
            clone.count_active_tables() <= 64 and len(compiler.select) + len(extra) <= column_limit
        )

    if fits(queryset):
        return queryset, []

    # The caller's joins are fixed. Search for the largest breadth-first
    # prefix that fits, preserving the already reconciled FK projections.
    base = queryset.select_related(None)
    base.query.select_related = original
    ordered = sorted(set(paths) | _parent_paths(paths), key=lambda path: (path.count("__"), path))

    def projected(count: int) -> tuple[QS, list[str]]:
        # A reverse one-to-one moved to prefetch may need a non-PK
        # column on its parent. Include it in each candidate's SQL budget.
        selected = set(ordered[:count])
        overflow = [path for path in paths if path not in selected]
        candidate = base.select_related(*ordered[:count]) if count else base
        lookups = [_relation_path(candidate.model, path, mode="prefetch") for path in overflow]
        return _project_relations(candidate, lookups), lookups

    low, high = 0, len(ordered)
    best = projected(0)
    while low + 1 < high:
        middle = (low + high) // 2
        candidate = projected(middle)
        if fits(candidate[0]):
            low, best = middle, candidate
        else:
            high = middle
    return best


def analyze_schema_for_relations(
    schema: type[BaseModel],
    exclude: tuple[str, ...] = (),
    *,
    model: type[Model] | None = None,
) -> dict[str, list[str]]:
    """Analyze a Pydantic schema and determine required ORM relations."""
    visited: set[type[BaseModel]] = set()

    hints = find_deep_relations(
        schema=schema,
        visited=visited,
        model=model,
    )

    raw_select = hints.get("select", [])
    raw_prefetch = hints.get("prefetch", [])

    clean_select = _remove_redundant_paths(raw_select)

    if exclude:
        clean_select = [path for path in clean_select if path.split("__", 1)[0] not in exclude]
        raw_prefetch = [path for path in raw_prefetch if path.split("__", 1)[0] not in exclude]

    if model is not None:
        clean_select = sorted(_relation_path(model, path) for path in clean_select)

    return {
        "select": clean_select,
        "prefetch": raw_prefetch,
    }


def _keep_prefetch_columns(model: type[Model], paths: list[str], deferred: list[str]) -> list[str]:
    """Keep parent values used to match and populate reverse FK collections."""
    for root in {path.partition("__")[0] for path in paths}:
        relation = prefetch_field(model, root)
        if relation is None or not relation.one_to_many:
            continue
        forward = getattr(relation, "field", None)
        if forward is None:
            continue
        # Django reuses the parent for back-references under a second schema.
        if f"{root}__{forward.name}" in paths:
            return []
        # A ForeignKey with to_field may need a non-PK column on each parent.
        keys = {column.name for column in forward.foreign_related_fields}
        deferred = [name for name in deferred if name not in keys]
    return deferred


def _keep_matching_keys(
    relation: Any,
    columns: set[str],
    deferred: bool,
    *,
    prefix: str = "",
    target: bool = False,
) -> None:
    """Preserve Django's matching columns on either side of a prefetched FK."""
    forward = getattr(relation, "field", relation)
    if not (forward.many_to_one or forward.one_to_one):
        return
    source_keys, target_keys = forward.local_related_fields, forward.foreign_related_fields
    if relation is not forward:
        source_keys, target_keys = target_keys, source_keys
    for key in target_keys if target else source_keys:
        aliases = {prefix + key.name, prefix + key.attname}
        if deferred:
            columns.difference_update(aliases)
        elif not key.primary_key and aliases.isdisjoint(columns):
            columns.add(prefix + key.name)


def _keep_prefetch_keys(
    model: type[Model],
    paths: list[str],
    joins: dict[str, Any] | bool,
    columns: set[str],
    deferred: bool,
) -> None:
    """Keep matching keys on the row Django uses to start each prefetch."""
    for path in paths:
        parent = model
        branch: dict[str, Any] = joins if isinstance(joins, dict) else {}
        prefix = ""
        for name in path.split("__"):
            relation = prefetch_field(parent, name)
            if relation is None or relation.related_model is None:
                break
            if relation.name in branch:
                prefix += relation.name + "__"
                # only("parent") already selects the entire joined row.
                if not deferred and not any(key.startswith(prefix) for key in columns):
                    break
                parent, branch = relation.related_model, branch[relation.name]
                continue

            # A lazy lookup of a deferred to_field can be routed to a
            # different database before Django matches the related rows.
            _keep_matching_keys(relation, columns, deferred, prefix=prefix)
            break


def build_query_plan(model_class: type[NovaModel]) -> QueryPlan:
    """Generate a QueryPlan from the Nova model's Pydantic contract."""
    config = getattr(model_class, "_nova_config", None)

    if config is None:
        return QueryPlan()

    schema = getattr(config, "pydantic_schema", None)

    if schema is None:
        return QueryPlan()

    hints = analyze_schema_for_relations(
        schema=schema,
        exclude=config.exclude_from_pydantic,
        model=model_class,
    )

    _validate_relations_exist(model_class, hints)

    deferred = _calculate_deferred_fields(
        model_class=model_class,
        schema=schema,
    )

    if deferred and hints["prefetch"]:
        deferred = _keep_prefetch_columns(model_class, hints["prefetch"], deferred)

    selected, overflow = _split_wide_joins(hints["select"])
    prefetched = [_relation_path(model_class, path, mode="prefetch") for path in overflow]
    return QueryPlan(
        select_related=selected,
        prefetch_related=sorted([*hints["prefetch"], *prefetched]),
        defer=deferred,
    )


def _implicit_paths(model: type[Model], depth: int, prefix: str = "") -> list[str]:
    """Expand Django's unrestricted joins before adding named schema paths."""
    if depth <= 0:
        return []
    paths: list[str] = []
    for relation in model._meta.fields:
        if (
            not relation.remote_field
            or relation.null
            or getattr(relation.remote_field, "parent_link", False)
        ):
            continue
        target = relation.related_model
        if not isinstance(target, type):
            continue
        path = prefix + relation.name
        children = _implicit_paths(target, depth - 1, path + "__")
        paths.extend(children or [path])
    return paths


def _existing_prefetches(queryset: QuerySet[Any]) -> tuple[str | Prefetch[str], ...]:
    return getattr(queryset, "_prefetch_related_lookups", ())


def _related_queryset(field: Any, database: str | None) -> QuerySet[Any]:
    target = field.related_model
    manager = (
        target._default_manager if field.one_to_many or field.many_to_many else target._base_manager
    )
    return manager.using(database) if database is not None else manager.all()


def _nested_requests(item: Prefetch[str], requests: set[str]) -> list[str]:
    """Delegate overlapping branches to the inner queryset that will load them."""
    if item.queryset is None:
        return []
    roots: set[str] = set()
    for lookup in _existing_prefetches(item.queryset):
        if isinstance(lookup, str):
            roots.add(lookup.partition("__")[0])
        else:
            roots.add(lookup.prefetch_through.partition("__")[0])
            roots.add(lookup.prefetch_to.partition("__")[0])
    if not roots:
        return []
    prefix = item.prefetch_to + "__"
    return [
        path[len(prefix) :]
        for path in requests
        if path.startswith(prefix) and path[len(prefix) :].partition("__")[0] in roots
    ]


def _prepare_prefetch(
    item: Prefetch[str], field: Any, database: str | None, children: list[str], nested: list[str]
) -> Prefetch[str]:
    """Bind only unpinned queries, preserving user filters and the original Prefetch."""
    related = item.queryset
    if related is None:
        if database is None:
            return item
        related = _related_queryset(field, database)
    elif database is not None and getattr(related, "_db", None) is None:
        related = related.using(database)
    related = _project_relations(related, children, source=field)
    if nested:
        related = _prefetch(related, nested)
    if related is item.queryset:
        return item
    bound = copy(item)
    bound.queryset = related
    return bound


def _prefetch[QS: QuerySet[Any]](queryset: QS, paths: list[str]) -> QS:
    """Keep generated queries on an explicitly chosen database despite read routers."""
    alias: str | None = getattr(queryset, "_db", None)
    supplied = _existing_prefetches(queryset)
    routed = alias is not None and bool(supplied) and bool(router.routers)
    if not paths and not routed:
        return queryset
    fields, deferred = queryset.query.deferred_loading
    nested_fields = {column for column in fields if "__" in column}
    projected_custom = any(
        isinstance(item, Prefetch)
        and item.queryset is not None
        and item.queryset.query.deferred_loading[0]
        for item in supplied
    )
    if (
        not nested_fields
        and not projected_custom
        and (not router.routers or (alias is None and not supplied))
    ):
        return queryset.prefetch_related(*paths)

    # Django applies a Prefetch queryset only to the final path component.
    # Bind each prefix once, leaving lookups supplied by the caller intact.
    roots = {path.partition("__")[0] for path in paths}
    requests = set(paths)
    retained: list[str | Prefetch[str]] = []
    aliases: dict[str, str | None] = {"": alias}
    custom: dict[str, list[int]] = {}
    source_names: dict[str, str] = {}
    for item in supplied:
        if isinstance(item, str) and (routed or item.partition("__")[0] in roots):
            # Django executes an earlier string before a later bound Prefetch.
            # Merge matching strings into the plan to avoid that unbound read.
            requests.add(item)
        else:
            retained.append(item)
            if not isinstance(item, str):
                if (
                    routed
                    or item.prefetch_through.partition("__")[0] in roots
                    or item.prefetch_to.partition("__")[0] in roots
                ):
                    requests.update(_parent_paths([item.prefetch_through]))
                    # Django traverses descendants via the destination attribute,
                    # but field metadata always belongs to the original source.
                    source_names[item.prefetch_to] = item.prefetch_through.rpartition("__")[2]
                    custom.setdefault(item.prefetch_to, []).append(len(retained) - 1)
                custom_alias = getattr(item.queryset, "_db", None)
                if custom_alias:
                    aliases[item.prefetch_to] = custom_alias

    # User lookups require matching keys even when the schema stops at
    # their parent. Keep the real path separate from any to_attr destination.
    required = requests | {item.prefetch_through for item in retained if not isinstance(item, str)}

    def children(path: str) -> list[str]:
        return [key[len(path) + 2 :] for key in required if key.startswith(path + "__")]

    covered = {item if isinstance(item, str) else item.prefetch_to for item in retained}
    generated: dict[str, str | Prefetch[str]] = {}
    targets: dict[str, type[Model]] = {"": queryset.model}
    planned = requests | _parent_paths(list(requests))
    for path in sorted(planned | custom.keys()):
        parent, _, name = path.rpartition("__")
        model = targets.get(parent)
        field = prefetch_field(model, source_names.get(path, name)) if model is not None else None
        if field is None or field.related_model is None:
            # Django can resolve custom prefetch descriptors without field metadata.
            if path in requests and path not in covered:
                generated[path] = path
            continue
        targets[path] = field.related_model
        database = aliases.setdefault(path, aliases[parent])
        for index in custom.get(path, ()):
            item = retained[index]
            if not isinstance(item, str):
                # Django executes an inner queryset's lookups before any
                # generated siblings. A second bound lookup would conflict.
                nested = _nested_requests(item, requests)
                for child in [*nested, *_parent_paths(nested)]:
                    covered.add(item.prefetch_to + "__" + child)
                retained[index] = _prepare_prefetch(
                    item, field, aliases[parent], children(item.prefetch_to), nested
                )
        if path in covered or path not in planned:
            continue
        sql_path = _relation_path(queryset.model, path) if nested_fields else path
        projection = {
            key[len(sql_path) + 2 :] for key in nested_fields if key.startswith(sql_path + "__")
        }
        if database is None and not projection:
            if path in requests:
                generated[path] = path
            continue
        related = _related_queryset(field, database)
        if projection:
            # A branch moved out of select_related no longer inherits the
            # root query's projection. Apply it on the generated query only.
            _keep_matching_keys(field, projection, deferred, target=True)
            _keep_prefetch_keys(field.related_model, children(path), False, projection, deferred)
            related = related.defer(*projection) if deferred else related.only(*projection)
        generated[path] = Prefetch(path, queryset=related)

    # A nested user lookup would otherwise fetch its unbound ancestors
    # first. Preserve user ordering (including to_attr dependencies).
    lookups: list[str | Prefetch[str]] = []
    for item in retained:
        if not isinstance(item, str):
            for parent in sorted(_parent_paths([item.prefetch_through])):
                if parent in generated:
                    lookups.append(generated.pop(parent))
        lookups.append(item)
    lookups.extend(generated.values())
    return queryset.prefetch_related(None).prefetch_related(*lookups)


def _project_relations[QS: QuerySet[Any]](
    qs: QS, prefetches: list[str], *, source: Any = None
) -> QS:
    """Keep matching keys using only joins that will run in the root query."""
    joins = qs.query.select_related
    fields, deferred = qs.query.deferred_loading
    if fields and (isinstance(joins, dict) or prefetches or source is not None):
        columns = {_relation_path(qs.model, column, mode="projection") for column in fields}
        if source is not None:
            _keep_matching_keys(source, columns, deferred, target=True)
        if isinstance(joins, dict):
            _keep_join_columns(qs.model, joins, columns, deferred)
        _keep_prefetch_keys(qs.model, prefetches, joins, columns, deferred)
        if columns != fields:
            qs = qs.defer(None).defer(*columns) if deferred else qs.only(*columns)
    return qs


def apply_plan[QS: QuerySet[Any]](
    queryset: QS,
    plan: QueryPlan,
) -> QS:
    """Apply a QueryPlan while preserving the original QuerySet type."""
    qs = queryset
    automatic: list[str] = plan.select_related
    prefetches = list(plan.prefetch_related)
    if automatic and qs.query.select_related is True:
        # Named paths replace unrestricted joins. Spell out both sets so a
        # nullable FK keeps its projection and doesn't force a second query.
        implicit = _implicit_paths(qs.model, qs.query.max_depth)
        qs = qs.select_related(None)
        if implicit:
            qs = qs.select_related(*implicit)
    supplied = [item.prefetch_to for item in _existing_prefetches(qs) if not isinstance(item, str)]
    if automatic and supplied:
        automatic = []
        for path in plan.select_related:
            lookup = _relation_path(qs.model, path, mode="prefetch")
            if any(lookup == name or lookup.startswith(name + "__") for name in supplied):
                prefetches.append(lookup)
            else:
                automatic.append(path)

    original = qs.query.select_related
    if automatic:
        qs = qs.select_related(*automatic)

    if plan.defer:
        qs = qs.defer(*plan.defer)

    if plan.only:
        qs = qs.only(*plan.only)

    qs = _project_relations(qs, prefetches)
    if automatic:
        qs, overflow = _fit_projection(qs, automatic, original)
        prefetches.extend(overflow)

    return _prefetch(qs, prefetches)


def apply_optimizations[QS: QuerySet[Any]](
    queryset: QS,
    model_class: type[NovaModel],
) -> QS:
    """Apply Nova's automatically generated query optimizations."""
    plan = build_query_plan(model_class)
    if plan.defer and not queryset.query.deferred_loading[1]:
        # Explicit only() columns take precedence over automatic deferrals.
        plan = replace(plan, defer=[])
    return apply_plan(queryset, plan)
