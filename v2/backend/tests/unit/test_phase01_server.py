from threading import Event

from fastapi.testclient import TestClient

from backend.server import server


def test_cancel_sends_one_terminal_and_stops_pipeline(monkeypatch):
    started, stopped = Event(), Event()

    class Pipeline:
        active_escalation = None

        def __init__(self, **kwargs):
            self.bus = kwargs["bus"]

        def cancel(self):
            stopped.set()

        def run(self, **kwargs):
            started.set()
            assert stopped.wait(3)
            self.bus.emit("completed", result={"status": "cancelled", "success": False})

    monkeypatch.setattr(server, "MultiAgentPipeline", Pipeline)
    client = TestClient(server.app)
    with client.websocket_connect("/ws/run") as socket:
        socket.send_json({"goal": "test"})
        assert started.wait(3)
        socket.send_json({"type": "cancel"})
        for _ in range(20):
            event = socket.receive_json()
            if event["type"] == "completed":
                assert event["result"]["status"] == "cancelled"
                assert event["result"]["success"] is False
                break
        else:
            raise AssertionError("No terminal event")
    assert stopped.is_set()


def test_disconnect_cancels_work(monkeypatch):
    started, stopped = Event(), Event()

    class Pipeline:
        active_escalation = None

        def __init__(self, **kwargs):
            pass

        def cancel(self):
            stopped.set()

        def run(self, **kwargs):
            started.set()
            stopped.wait(3)

    monkeypatch.setattr(server, "MultiAgentPipeline", Pipeline)
    client = TestClient(server.app)
    with client.websocket_connect("/ws/run") as socket:
        socket.send_json({"goal": "test"})
        assert started.wait(3)
    assert stopped.wait(3)
