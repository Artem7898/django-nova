"""
True Async QuerySet wrapper.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.db.models import QuerySet

if TYPE_CHECKING:
    from nova.typing.models import NovaModel


class AsyncTypedQuerySet[ModelT: NovaModel](QuerySet[Any]):
    """
    A strictly typed Async QuerySet.
    """

    def aauto(self) -> AsyncTypedQuerySet[ModelT]:
        from nova.query.planner import apply_optimizations

        model_cls = cast("type[NovaModel]", self.model)
        return apply_optimizations(self, model_cls)

    async def alist(self) -> list[ModelT]:
        """Materialize the async queryset into a list."""
        return [cast(ModelT, obj) async for obj in self]
