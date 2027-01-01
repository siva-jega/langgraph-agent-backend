"""Memory tools: the blocking Mem0 client must run off the event loop.

``mem0.MemoryClient`` sends its requests with a synchronous ``httpx.Client``
(300 s timeout) and pings the Mem0 API when it is created. The async memory
tools called it directly, so every add or search froze every other chat stream
in the process until Mem0 answered.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from typing import Any, Callable

import pytest

from common.tools.providers.memory import tools as memory_tools
from common.tools.providers.memory.tools import add_memory, get_memories

_CONFIG = {"configurable": {"user_id": "user-1"}}


class _FakeMem0:
    """Stands in for ``mem0.MemoryClient``; records which thread each call ran on."""

    def __init__(self) -> None:
        self.init_threads: list[int] = []
        self.init_api_keys: list[Any] = []
        self.add_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.on_init: Callable[[], None] = lambda: None
        self.on_add: Callable[[], Any] = lambda: {"results": []}
        self.on_search: Callable[[], Any] = lambda: {"results": []}

    def factory(self, api_key: Any = None) -> "_FakeMem0":
        self.init_threads.append(threading.get_ident())
        self.init_api_keys.append(api_key)
        self.on_init()
        return self

    def add(self, messages: Any, **kwargs: Any) -> Any:
        self.add_calls.append({"messages": messages, "thread": threading.get_ident(), **kwargs})
        return self.on_add()

    def search(self, query: str, **kwargs: Any) -> Any:
        self.search_calls.append({"query": query, "thread": threading.get_ident(), **kwargs})
        return self.on_search()


@pytest.fixture
def fake_mem0(monkeypatch: pytest.MonkeyPatch) -> _FakeMem0:
    fake = _FakeMem0()
    module = types.ModuleType("mem0")
    module.MemoryClient = fake.factory  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mem0", module)
    monkeypatch.setattr(memory_tools, "_mem0_client", None)
    return fake


async def _invoke(tool: Any, args: dict[str, Any], config: dict[str, Any] = _CONFIG) -> Any:
    """Run a tool as the agent's ToolNode does; returns the ToolMessage."""
    return await tool.ainvoke(
        {"name": tool.name, "args": args, "id": "call-1", "type": "tool_call"},
        config=config,
    )


async def test_add_memory_keeps_the_event_loop_free_while_mem0_answers(fake_mem0: _FakeMem0) -> None:
    loop_thread = threading.get_ident()
    loop_ran = threading.Event()
    seen: dict[str, Any] = {}

    def on_add() -> Any:
        # The flag is set by a coroutine on the event loop, so it can only be
        # set while Mem0 is "answering" if the loop is not blocked by this call.
        seen["loop_ran_meanwhile"] = loop_ran.wait(timeout=2)
        return {"results": []}

    fake_mem0.on_add = on_add

    async def other_request() -> None:
        loop_ran.set()

    message, _ = await asyncio.gather(
        _invoke(add_memory, {"memory": "Prefers delivery after 6 pm"}),
        other_request(),
    )

    assert message.artifact["data"]["success"] is True
    assert seen["loop_ran_meanwhile"] is True
    assert fake_mem0.add_calls[0]["thread"] != loop_thread
    assert fake_mem0.init_threads == [fake_mem0.init_threads[0]]
    assert fake_mem0.init_threads[0] != loop_thread


async def test_get_memories_keeps_the_event_loop_free_while_mem0_answers(fake_mem0: _FakeMem0) -> None:
    loop_thread = threading.get_ident()
    loop_ran = threading.Event()
    seen: dict[str, Any] = {}

    def on_search() -> Any:
        seen["loop_ran_meanwhile"] = loop_ran.wait(timeout=2)
        return {"results": [{"id": 7, "memory": "Prefers delivery after 6 pm", "metadata": {"src": "chat"}}]}

    fake_mem0.on_search = on_search

    async def other_request() -> None:
        loop_ran.set()

    message, _ = await asyncio.gather(
        _invoke(get_memories, {"query": "delivery time"}),
        other_request(),
    )

    assert seen["loop_ran_meanwhile"] is True
    assert fake_mem0.search_calls[0]["thread"] != loop_thread
    assert fake_mem0.init_threads[0] != loop_thread
    assert message.artifact["data"] == {
        "count": 1,
        "memories": [{"id": "7", "memory": "Prefers delivery after 6 pm"}],
    }


async def test_memory_tools_send_the_same_arguments_to_mem0(fake_mem0: _FakeMem0) -> None:
    await _invoke(add_memory, {"memory": "Size 9 shoes", "metadata": {"topic": "size"}})
    await _invoke(get_memories, {"query": "shoe size", "limit": 3})

    add = fake_mem0.add_calls[0]
    assert (add["messages"], add["user_id"], add["metadata"]) == ("Size 9 shoes", "user-1", {"topic": "size"})
    search = fake_mem0.search_calls[0]
    assert (search["query"], search["filters"], search["top_k"]) == ("shoe size", {"user_id": "user-1"}, 3)
    # One shared client, built once with the key from the config (None → MEM0_API_KEY).
    assert fake_mem0.init_api_keys == [None]


async def test_concurrent_first_calls_build_one_client(fake_mem0: _FakeMem0) -> None:
    building = threading.Event()
    release = threading.Event()

    def on_init() -> None:
        building.set()
        release.wait(timeout=2)

    fake_mem0.on_init = on_init

    async def release_once_building() -> None:
        await asyncio.to_thread(building.wait, 2)
        await asyncio.sleep(0.05)  # let the other call reach the lock
        release.set()

    results = await asyncio.gather(
        _invoke(get_memories, {"query": "a"}),
        _invoke(get_memories, {"query": "b"}),
        release_once_building(),
    )

    assert all(m.artifact["data"]["count"] == 0 for m in results[:2])
    assert len(fake_mem0.init_threads) == 1
    assert sorted(c["query"] for c in fake_mem0.search_calls) == ["a", "b"]


async def test_missing_user_id_does_not_contact_mem0(fake_mem0: _FakeMem0) -> None:
    add = await _invoke(add_memory, {"memory": "x"}, config={"configurable": {}})
    search = await _invoke(get_memories, {"query": "x"}, config={"configurable": {}})

    assert add.artifact["data"] == {"success": False, "error": "No user_id"}
    assert search.artifact["data"] == {"success": False, "error": "No user_id"}
    assert fake_mem0.init_threads == []


async def test_mem0_errors_become_a_failed_tool_result(fake_mem0: _FakeMem0) -> None:
    def fail() -> Any:
        raise RuntimeError("Mem0 is down")

    fake_mem0.on_add = fail
    fake_mem0.on_search = fail

    add = await _invoke(add_memory, {"memory": "x"})
    search = await _invoke(get_memories, {"query": "x"})

    assert add.artifact["data"] == {"success": False, "error": "Mem0 is down"}
    assert search.artifact["data"] == {"success": False, "error": "Mem0 is down"}
