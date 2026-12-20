"""Runtime consumers must be able to resolve the optional types in our signatures."""

from typing import Any, get_type_hints

from django.db.models import Model
from pydantic import BaseModel

from nova.cache.backends.null import NullCacheBackend
from nova.cache.dependencies import QueryDependencies, query_dependencies
from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache
from nova.query.relations import _unwrap_core_type, find_deep_relations, prefetch_field
from nova.typing.models import NovaModel


def test_optional_relation_types_resolve_for_introspection() -> None:
    namespace = {"Model": Model}
    hints = get_type_hints(find_deep_relations, localns=namespace)
    assert hints["visited"] == set[type[BaseModel]] | None
    assert hints["exclude"] == set[str] | None
    assert hints["model"] == type[Model] | None
    assert get_type_hints(prefetch_field, localns=namespace)["return"] == Any | None
    assert get_type_hints(_unwrap_core_type)["return"] == type[Any] | None


def test_optional_cache_types_resolve_for_introspection() -> None:
    hints = get_type_hints(connect_invalidation, localns={"NovaModel": NovaModel})
    assert hints["cache"] == QuerySetCache[Any] | None
    assert get_type_hints(query_dependencies)["return"] == QueryDependencies | None
    getter = get_type_hints(NullCacheBackend.get)
    assert getter["default"] == getter["return"] == Any | None
