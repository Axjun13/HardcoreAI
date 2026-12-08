import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import serial_monitor  # noqa: E402
from services.serial_monitor import SerialError, SerialManager  # noqa: E402


@pytest.fixture
def mgr():
    manager = SerialManager(allow_urls=True)
    yield manager
    manager.close_all()


def _wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_lines_are_split_and_partial_text_is_flushed(mgr):
    mgr.open("loop://", 115200)
    mgr.write("loop://", "hello\r\nworld\n")
    mgr.write("loop://", "no newline yet")
    assert _wait_for(lambda: len(mgr.recent("loop://")) >= 3)
    assert [e["text"] for e in mgr.recent("loop://")] == ["hello", "world", "no newline yet"]
    assert [e["seq"] for e in mgr.recent("loop://")] == [1, 2, 3]
    assert [e["text"] for e in mgr.recent("loop://", after_seq=2)] == ["no newline yet"]


def test_subscribers_receive_live_lines(mgr):
    async def run():
        mgr.open("loop://", 9600)
        task = asyncio.create_task(mgr.collect("loop://", seconds=1.0))
        await asyncio.sleep(0.1)
        mgr.write("loop://", "temp=23.5\n")
        return await task

    lines = asyncio.run(run())
    assert [e["text"] for e in lines] == ["temp=23.5"]


def test_released_closes_ports_and_reopens_them(mgr):
    mgr.open("loop://", 57600)
    with mgr.released(delay_s=0.05) as paused:
        assert paused == {"loop://": 57600}
        assert mgr.open_ports() == {}
        assert mgr.status("loop://")["state"] == "closed"
    assert _wait_for(lambda: mgr.open_ports() == {"loop://": 57600})


def test_bad_baud_and_writes_to_closed_ports_are_rejected(mgr):
    with pytest.raises(SerialError):
        mgr.open("loop://", 12345)
    with pytest.raises(SerialError):
        mgr.write("loop://", "x")


def test_api_manager_refuses_urls_and_unknown_ports(monkeypatch):
    monkeypatch.setattr(serial_monitor, "list_ports", lambda: [{"port": "COM3", "description": "", "hwid": ""}])
    real = SerialManager()
    for port in ("socket://example.com:80", "loop://", "COM99"):
        with pytest.raises(SerialError, match="not found"):
            real.open(port, 115200)


def test_agent_read_serial_reads_the_only_port_and_closes_it(monkeypatch, mgr):
    from agent.tools import CodingToolbox

    monkeypatch.setattr(serial_monitor, "manager", mgr)
    monkeypatch.setattr(serial_monitor, "list_ports", lambda: [{"port": "loop://", "description": "", "hwid": ""}])
    tb = CodingToolbox(
        project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
        files={"platformio.ini": {"language": "ini", "content": "[env:x]\nmonitor_speed = 9600\n"}},
    )

    def board_prints():
        assert _wait_for(lambda: "loop://" in mgr.open_ports())
        mgr.write("loop://", "BME280 ok\nT=24.1C H=40%\n")

    threading.Thread(target=board_prints, daemon=True).start()
    result = tb.read_serial(seconds=1)
    assert "loop:// at 9600 baud" in result
    assert "T=24.1C H=40%" in result
    assert mgr.open_ports() == {}  # it closes a port it opened itself


def test_agent_read_serial_explains_when_no_port(monkeypatch, mgr):
    from agent.tools import CodingToolbox

    monkeypatch.setattr(serial_monitor, "manager", mgr)
    monkeypatch.setattr(serial_monitor, "list_ports", lambda: [])
    tb = CodingToolbox(project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []}, files={})
    assert "No serial port found" in tb.read_serial(seconds=1)


def test_serial_endpoints_open_send_close(monkeypatch, mgr):
    from fastapi.testclient import TestClient

    from api.routers import serial as serial_router
    from core.security import get_current_user_id
    from main import app

    monkeypatch.setattr(serial_router, "manager", mgr)
    monkeypatch.setattr(serial_router, "list_ports", lambda: [{"port": "loop://", "description": "test", "hwid": ""}])
    app.dependency_overrides[get_current_user_id] = lambda: "user"
    try:
        client = TestClient(app)
        ports = client.get("/api/serial/ports").json()
        assert ports["ports"][0]["port"] == "loop://" and 115200 in ports["baud_rates"]
        assert client.post("/api/serial/open", json={"port": "loop://", "baud": 115200}).json()["open"] is True
        assert client.post("/api/serial/send", json={"port": "loop://", "data": "ping", "line_ending": "crlf"}).json()["written"] == 6
        assert _wait_for(lambda: [e["text"] for e in mgr.recent("loop://")] == ["ping"])
        assert client.post("/api/serial/send", json={"port": "loop://", "data": "x", "line_ending": "weird"}).status_code == 422
        assert client.post("/api/serial/close", json={"port": "loop://"}).json()["open"] is False
        assert client.post("/api/serial/send", json={"port": "loop://", "data": "x"}).status_code == 409
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
