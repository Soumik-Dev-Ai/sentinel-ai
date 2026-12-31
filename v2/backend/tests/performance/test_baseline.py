"""Small deterministic fixtures. Run explicitly with --durations=10."""

from backend.llm.router import LLMRouter
from backend.memory.vector_store import VectorStore
from backend.orchestrator.base import EventBus
from backend.tests.conftest import MockProvider


def test_memory_cold_and_warm(tmp_path):
    store = VectorStore(tmp_path)
    for i in range(100):
        store.add(kind="solved", goal=f"fixture {i}", summary=f"solution {i}")
    assert store.count() == 100
    assert store.query_closest("fixture 1")
    reloaded = VectorStore(tmp_path)
    assert reloaded.count() == 100
    assert reloaded.query_closest("fixture 1")


def test_provider_call_fixture():
    provider = MockProvider([{"thought": "fixture response"}])
    router = LLMRouter(providers=[provider])
    assert router.chat([]).thought == "fixture response"
    assert len(provider.calls) == 1


def test_event_volume_and_workspace_fixture(tmp_path):
    events = []
    bus = EventBus()
    bus.subscribe(lambda event: events.append(event.to_dict()))
    for _ in range(10000):
        bus.emit("agent_stream", token="x")
    assert [event["seq"] for event in events] == list(range(1, 10001))
    data = b"x" * 65536
    (tmp_path / "input.txt").write_bytes(data)
    assert (tmp_path / "input.txt").stat().st_size == len(data)
