from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from coding_agent.addons.inbox.sqlite import SqliteInboxStore, inbox_path

from core_harness import InboxConflict, InboxError, InboxItem, InboxOwnershipError, MemoryInboxStore

Factory = Callable[[Path], Any]
STORES: dict[str, Factory] = {
    "memory": lambda _path: MemoryInboxStore(),
    "sqlite": lambda path: SqliteInboxStore(path / "inbox.sqlite3"),
}


def item(text: str, *, session: str = "s1", wake: bool = False, key: str | None = None,
         origin: str = "automated", payload: dict | None = None) -> InboxItem:
    extra = {} if key is None else {"key": key}
    return InboxItem(session_id=session, kind="job", content=text, wake=wake, origin=origin, source_id="j1",
                     payload=payload or {}, **extra)


def run(store_name: str, tmp_path: Path, scenario: Callable[[Any], Awaitable[None]]) -> None:
    store = STORES[store_name](tmp_path)

    async def main() -> None:
        try:
            await scenario(store)
        finally:
            close = getattr(store, "close", None)
            if close is not None:
                close()

    asyncio.run(main())


@pytest.fixture(params=sorted(STORES))
def store_name(request: pytest.FixtureRequest) -> str:
    return request.param


def test_put_assigns_order_and_preserves_the_envelope(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        first = await store.put(item("one", payload={"exit_code": 0}))
        second = await store.put(item("two", wake=True))
        assert first.accepted and first.durable
        assert second.item.sequence > first.item.sequence
        [stored_one, stored_two] = await store.items("s1")
        assert stored_one.payload == {"exit_code": 0} and stored_one.text == "one"
        assert stored_two.wake is True and stored_two.state == "pending"
        assert await store.items("other") == []

    run(store_name, tmp_path, scenario)


def test_duplicate_keys_deduplicate_and_conflicting_content_is_rejected(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        first = await store.put(item("exit=0", key="job:1:closed"))
        retry = await store.put(item("exit=0", key="job:1:closed"))
        assert not retry.accepted and retry.item.id == first.item.id
        with pytest.raises(InboxConflict):
            await store.put(item("exit=1", key="job:1:closed"))
        await store.put(item("exit=0", key="job:1:closed", session="s2"))
        assert len(await store.items("s1")) == 1 and len(await store.items("s2")) == 1

    run(store_name, tmp_path, scenario)


def test_claim_takes_automated_items_in_order_and_respects_bounds(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        await store.put(item("a" * 10))
        await store.put(item("b" * 10))
        await store.put(item("steer", origin="user"))
        await store.put(item("c" * 10))
        batch = await store.claim("s1", owner="o", limit=2, max_chars=100)
        assert [entry.text for entry in batch] == ["a" * 10, "b" * 10]
        assert all(entry.state == "claimed" for entry in batch)
        rest = await store.claim("s1", owner="o", limit=10, max_chars=5)
        assert [entry.text for entry in rest] == ["c" * 10]
        assert await store.claim("s1", owner="o", limit=10, max_chars=100) == []

    run(store_name, tmp_path, scenario)


def test_character_budget_stops_at_the_first_item_that_does_not_fit(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        for text in ("x" * 4, "y" * 8, "z"):
            await store.put(item(text))
        batch = await store.claim("s1", owner="o", limit=10, max_chars=10)
        assert [entry.text for entry in batch] == ["x" * 4]

    run(store_name, tmp_path, scenario)


def test_acknowledge_and_release_require_the_claiming_owner(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        await store.put(item("one"))
        await store.put(item("two"))
        one, two = await store.claim("s1", owner="owner-a", limit=2, max_chars=100)
        with pytest.raises(InboxOwnershipError):
            await store.acknowledge("s1", owner="owner-b", ids=[one.id])
        with pytest.raises(InboxOwnershipError):
            await store.release("s2", owner="owner-a", ids=[one.id])
        await store.acknowledge("s1", owner="owner-a", ids=[one.id])
        await store.release("s1", owner="owner-a", ids=[two.id])
        with pytest.raises(InboxOwnershipError):
            await store.acknowledge("s1", owner="owner-a", ids=[one.id])
        stats = await store.stats("s1")
        assert (stats.pending, stats.claimed, stats.delivered) == (1, 0, 1)
        assert [entry.text for entry in await store.items("s1", state="pending")] == ["two"]

    run(store_name, tmp_path, scenario)


def test_recover_settles_recorded_claims_and_releases_the_rest(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        await store.put(item("recorded"))
        await store.put(item("lost", wake=True))
        recorded, lost = await store.claim("s1", owner="dead", limit=2, max_chars=100)
        assert await store.recover("s1", owner="new", delivered={recorded.id}) == 1
        stats = await store.stats("s1")
        assert (stats.pending, stats.waking, stats.claimed, stats.delivered) == (1, 1, 0, 1)
        [again] = await store.claim("s1", owner="new", limit=5, max_chars=100)
        assert again.id == lost.id

    run(store_name, tmp_path, scenario)


def test_sqlite_rows_survive_reopening(tmp_path: Path) -> None:
    path = tmp_path / "inbox.sqlite3"

    async def scenario() -> None:
        first = SqliteInboxStore(path)
        accepted = await first.put(item("survives", wake=True, key="job:7:closed"))
        first.close()
        second = SqliteInboxStore(path)
        [restored] = await second.items("s1")
        assert restored.id == accepted.item.id and restored.wake and restored.text == "survives"
        assert not (await second.put(item("survives", wake=True, key="job:7:closed"))).accepted
        second.close()

    asyncio.run(scenario())


def test_sqlite_store_is_private_and_versioned(tmp_path: Path) -> None:
    path = tmp_path / "state" / "inbox.sqlite3"

    async def scenario() -> None:
        store = SqliteInboxStore(path)
        await store.stats("s1")
        store.close()

    asyncio.run(scenario())
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_sqlite_refuses_a_newer_schema(tmp_path: Path) -> None:
    path = tmp_path / "inbox.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 99")

    async def scenario() -> None:
        with pytest.raises(InboxError):
            await SqliteInboxStore(path).stats("s1")

    asyncio.run(scenario())


def test_sqlite_rejects_invalid_session_ids(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = SqliteInboxStore(tmp_path / "inbox.sqlite3")
        with pytest.raises(ValueError):
            await store.items("../escape")
        store.close()

    asyncio.run(scenario())


def test_two_processes_share_the_database_without_crossing_sessions(tmp_path: Path) -> None:
    path = tmp_path / "inbox.sqlite3"

    async def scenario() -> None:
        left, right = SqliteInboxStore(path), SqliteInboxStore(path)
        await asyncio.gather(*(left.put(item(f"l{index}", session="left")) for index in range(20)),
                             *(right.put(item(f"r{index}", session="right")) for index in range(20)))
        assert len(await right.items("left")) == 20 and len(await left.items("right")) == 20
        claimed = await left.claim("left", owner="l", limit=50, max_chars=10_000)
        assert {entry.session_id for entry in claimed} == {"left"}
        left.close()
        right.close()

    asyncio.run(scenario())


def test_default_path_lives_under_the_symphony_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path))
    assert inbox_path() == tmp_path.resolve() / "inbox" / "inbox.sqlite3"


def _user(text: str, delivery: str) -> InboxItem:
    return InboxItem(session_id="s1", kind="user", origin="user", content=text, wake=True, delivery=delivery)


def test_user_messages_are_claimed_only_by_id(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        for entry in (item("job", wake=True), _user("now", "steer")):
            await store.put(entry)
        later = (await store.put(_user("later", "queue"))).item
        assert (await store.stats("s1")).waking == 1
        assert [entry.text for entry in await store.claim("s1", owner="me", limit=9, max_chars=999)] == ["job"]
        assert await store.claim_item("other", later.id, owner="me") is None
        assert await store.claim_item("s1", later.id, owner="me", delivery="steer") is None
        claimed = await store.claim_item("s1", later.id, owner="me", delivery="queue")
        assert (claimed.text, claimed.delivery, claimed.state) == ("later", "queue", "claimed")
        assert await store.claim_item("s1", later.id, owner="me") is None
        await store.acknowledge("s1", owner="me", ids=[later.id])

    run(store_name, tmp_path, scenario)


def test_only_pending_messages_can_be_redirected_or_withdrawn(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        first = (await store.put(_user("first", "queue"))).item
        second = (await store.put(_user("second", "queue"))).item
        assert await store.redirect("s1", second.id, "steer")
        assert not await store.redirect("other", first.id, "steer")
        assert (await store.claim_item("s1", second.id, owner="me")).id == second.id
        assert not await store.redirect("s1", second.id, "queue")
        assert await store.withdraw("s1", second.id) is None
        assert (await store.withdraw("s1", first.id)).text == "first"
        assert [entry.text for entry in await store.items("s1")] == ["second"]

    run(store_name, tmp_path, scenario)


def test_sqlite_upgrades_a_version_one_database(tmp_path: Path) -> None:
    from coding_agent.addons.inbox import sqlite

    path = tmp_path / "inbox.sqlite3"
    connection = sqlite3.connect(path)
    for statement in sqlite._MIGRATIONS[0]:
        connection.execute(statement)
    old = item("from before", key="job:1", wake=True)
    connection.execute(
        "INSERT INTO inbox_items (id, session_id, item_key, kind, origin, wake, source_id, content, payload, digest,"
        " state, created_at, updated_at) VALUES (?, 's1', 'job:1', 'job', 'automated', 1, 'j1', ?, '{}', ?,"
        " 'pending', 0, 0)", (old.id, '"from before"', old.digest()))
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()

    async def main() -> None:
        store = SqliteInboxStore(path)
        assert not (await store.put(old)).accepted
        [claimed] = await store.claim("s1", owner="me", limit=9, max_chars=999)
        assert (claimed.text, claimed.delivery) == ("from before", "steer")
        store.close()

    asyncio.run(main())


def test_transfer_moves_a_pending_message_in_one_step(store_name: str, tmp_path: Path) -> None:
    async def scenario(store: Any) -> None:
        moved = (await store.put(_user("typed", "queue"))).item
        assert not await store.transfer("other", moved.id, "s2")
        assert await store.transfer("s1", moved.id, "s2")
        assert await store.items("s1") == []
        [entry] = await store.items("s2")
        assert (entry.id, entry.session_id, entry.text, entry.delivery) == (moved.id, "s2", "typed", "queue")
        assert await store.claim_item("s2", moved.id, owner="me") is not None
        assert not await store.transfer("s2", moved.id, "s1")

    run(store_name, tmp_path, scenario)
