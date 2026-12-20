from nova.cache.backends.null import NullCacheBackend


class OpaqueValue:
    def __eq__(self, other: object) -> bool:
        raise AssertionError("Deleting a key must not compare its cached value")


def test_deleting_opaque_and_nullable_values_counts_only_existing_keys() -> None:
    backend = NullCacheBackend()
    value = OpaqueValue()
    backend.set(key="one", value=value, ttl=None)
    assert backend.delete("one") is True
    assert backend.delete("one") is False
    backend.set_many(values={"one": value, "two": None, "keep": 0}, ttl=None)
    assert backend.delete_many([]) == 0
    assert backend.delete_many(["unknown", "two", "two", "one"]) == 2
    assert backend.delete_many(["one", "two"]) == 0
    assert backend.size() == 1
    assert backend.get("keep") == 0


def test_writes_and_deletes_only_clear_affected_query_deadlines() -> None:
    backend = NullCacheBackend()
    lock, deadlines = backend.query_lifetimes()
    with lock:
        deadlines.update(a=4.0, b=5.0, c=6.0)
    backend.set_many(values={"a": 1, "b": 2})
    assert deadlines == {"c": 6.0}
    with lock:
        deadlines.update(a=2.0, b=3.0)
    backend.set(key="a", value=None)
    assert deadlines == {"b": 3.0, "c": 6.0}
    assert backend.delete_many(["b", "c"]) == 1
    assert not deadlines


def test_null_backend_capabilities_and_statistics() -> None:
    backend = NullCacheBackend()
    assert backend.supports_ttl is False
    assert backend.supports_atomic_increment is False
    assert backend.supports_pattern_delete is False
    backend.set("a", 1)
    assert backend.stats() == {"backend": "null", "currsize": 1, "maxsize": None, "ttl": None}
