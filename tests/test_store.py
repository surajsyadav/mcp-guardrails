from mcp_guardrails.store import KEY_PREFIX, Store, hash_key


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_create_and_verify() -> None:
    store = Store()
    key_id, key = store.create_key("alice", ["sales", " docs ", ""])
    principal = store.verify(key)
    assert principal is not None
    assert principal.key_id == key_id
    assert principal.name == "alice"
    assert principal.groups == {"sales", "docs"}


def test_only_the_hash_is_stored() -> None:
    store = Store()
    _, key = store.create_key("alice", ["sales"])
    rows = store._db.execute("SELECT * FROM api_keys").fetchall()
    stored = [str(value) for row in rows for value in tuple(row)]
    assert key not in stored
    assert hash_key(key) in stored


def test_unknown_and_malformed_keys_are_rejected() -> None:
    store = Store()
    store.create_key("alice", ["sales"])
    for token in (None, "", "not-a-key", KEY_PREFIX + "made-up"):
        assert store.verify(token) is None


def test_keys_expire() -> None:
    clock = Clock()
    store = Store(clock=clock)
    _, key = store.create_key("temp", ["sales"], days=1)
    clock.now += 86_400 - 1
    assert store.verify(key) is not None
    clock.now += 2
    assert store.verify(key) is None


def test_days_none_never_expires() -> None:
    clock = Clock()
    store = Store(clock=clock)
    _, key = store.create_key("service", ["sales"], days=None)
    clock.now += 10 * 365 * 86_400
    assert store.verify(key) is not None


def test_revoke() -> None:
    store = Store()
    key_id, key = store.create_key("alice", ["sales"])
    assert store.revoke(key_id) is True
    assert store.verify(key) is None
    assert store.revoke(key_id) is False
    assert store.revoke("key_missing") is False
    [listed] = store.list_keys()
    assert listed["revoked_at"] is not None
    assert "key_hash" not in listed


def test_recent_results_are_per_key_and_skip_denied_calls() -> None:
    clock = Clock()
    store = Store(clock=clock)
    _, key_a = store.create_key("a", ["sales"])
    _, key_b = store.create_key("b", ["sales"])
    a, b = store.verify(key_a), store.verify(key_b)

    store.record(principal=a, tool="monthly_sales", arguments={}, outcome="ok", result={"total": 1})
    store.record(principal=a, tool="search_docs", arguments={}, outcome="denied")
    store.record(principal=b, tool="monthly_sales", arguments={}, outcome="ok", result={"total": 2})
    store.record(principal=a, tool="verify_answer", arguments={}, outcome="ok", result={"ok": True})

    assert store.recent_results(a.key_id, since=0, exclude_tools={"verify_answer"}) == [{"total": 1}]
    assert store.recent_results(a.key_id, since=clock.now + 1) == []

    newest = store.audit_tail(limit=2)
    assert [row["tool"] for row in newest] == ["verify_answer", "monthly_sales"]
    assert "result" not in newest[0]
