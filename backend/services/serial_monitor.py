"""Live serial monitor: read a board's serial port and fan lines out to clients.

One reader thread per open port pushes decoded lines into a per-port channel
(ring buffer + subscribers). Subscribers are asyncio queues, so the SSE
endpoint and the agent's read_serial tool can both watch the same port.
Flashing needs the port, so `released()` closes every open port for the
duration of an upload and reopens them afterwards; channels and their
subscribers survive that.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterator

BAUD_RATES = (300, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200, 230400, 250000, 460800, 921600)
MAX_LINE = 4000          # characters kept from one line
PARTIAL_FLUSH_S = 0.3    # emit text without a newline after this long
BUFFER_LINES = 2000


class SerialError(RuntimeError):
    pass


def list_ports() -> list[dict[str, str]]:
    from serial.tools import list_ports as lp

    ports = []
    for info in sorted(lp.comports(), key=lambda p: p.device):
        ports.append({
            "port": info.device,
            "description": info.description or "",
            "hwid": info.hwid or "",
        })
    return ports


@dataclass
class _Channel:
    lines: deque = field(default_factory=lambda: deque(maxlen=BUFFER_LINES))
    seq: int = 0
    subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = field(default_factory=list)
    state: str = "closed"
    baud: int = 0


class _Reader:
    def __init__(self, manager: "SerialManager", port: str, baud: int, handle: Any):
        self.manager, self.port, self.baud, self.handle = manager, port, baud, handle
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"serial-{port}", daemon=True)

    def _run(self) -> None:
        buffer = bytearray()
        last_data = time.monotonic()
        while not self.stop.is_set():
            try:
                chunk = self.handle.read(self.handle.in_waiting or 1)
            except Exception as exc:  # noqa: BLE001 — unplugged, driver error
                if not self.stop.is_set():
                    self.manager._reader_failed(self.port, f"Serial port error: {exc}")
                return
            now = time.monotonic()
            if chunk:
                buffer.extend(chunk)
                last_data = now
                while b"\n" in buffer:
                    line, _, rest = bytes(buffer).partition(b"\n")
                    buffer = bytearray(rest)
                    self.manager._publish_line(self.port, line)
            if buffer and (now - last_data >= PARTIAL_FLUSH_S or len(buffer) > MAX_LINE):
                self.manager._publish_line(self.port, bytes(buffer))
                buffer.clear()

    def close(self) -> None:
        self.stop.set()
        with contextlib.suppress(Exception):
            self.handle.close()
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=2)


class SerialManager:
    def __init__(self, *, allow_urls: bool = False):
        # allow_urls lets tests use pyserial's loop:// device. The API never
        # sets it: URLs such as socket:// would open network connections.
        self.allow_urls = allow_urls
        self._lock = threading.RLock()
        self._readers: dict[str, _Reader] = {}
        self._channels: dict[str, _Channel] = {}

    # ── internals ──────────────────────────────────────────────────────────
    def _channel(self, port: str) -> _Channel:
        with self._lock:
            return self._channels.setdefault(port, _Channel())

    def _emit(self, port: str, event: dict[str, Any]) -> None:
        channel = self._channel(port)
        for loop, queue in list(channel.subscribers):
            with contextlib.suppress(RuntimeError):  # loop already closed
                loop.call_soon_threadsafe(_offer, queue, event)

    def _publish_line(self, port: str, raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace").rstrip("\r")[:MAX_LINE]
        channel = self._channel(port)
        with self._lock:
            channel.seq += 1
            event = {"type": "line", "port": port, "seq": channel.seq, "text": text, "t": round(time.time(), 3)}
            channel.lines.append(event)
        self._emit(port, event)

    def _set_state(self, port: str, state: str, text: str = "") -> None:
        channel = self._channel(port)
        channel.state = state
        self._emit(port, {"type": "status", "port": port, "state": state, "baud": channel.baud, "text": text})

    def _reader_failed(self, port: str, message: str) -> None:
        with self._lock:
            reader = self._readers.pop(port, None)
        if reader:
            reader.stop.set()
            with contextlib.suppress(Exception):
                reader.handle.close()
        self._set_state(port, "error", message)

    def _validate(self, port: str) -> None:
        if self.allow_urls and "://" in port:
            return
        if port not in {p["port"] for p in list_ports()}:
            raise SerialError(f"Serial port {port!r} was not found. Plug the board in and refresh the port list.")

    # ── public API ─────────────────────────────────────────────────────────
    def open(self, port: str, baud: int = 115200) -> dict[str, Any]:
        import serial

        port = str(port or "").strip()
        baud = int(baud)
        if baud not in BAUD_RATES:
            raise SerialError(f"Unsupported baud rate {baud}.")
        self._validate(port)
        with self._lock:
            current = self._readers.get(port)
            if current and current.baud == baud:
                return self.status(port)
            if current:
                current.close()
                self._readers.pop(port, None)
            try:
                handle = serial.serial_for_url(port, baudrate=baud, timeout=0.1)
            except Exception as exc:  # noqa: BLE001
                raise SerialError(f"Could not open {port}: {exc}. Is another program (or a flash) using it?") from exc
            reader = _Reader(self, port, baud, handle)
            self._readers[port] = reader
            self._channel(port).baud = baud
            reader.thread.start()
        self._set_state(port, "open", f"Connected to {port} at {baud} baud.")
        return self.status(port)

    def close(self, port: str, *, state: str = "closed", text: str = "") -> None:
        with self._lock:
            reader = self._readers.pop(port, None)
        if reader:
            reader.close()
        self._set_state(port, state, text or f"Disconnected from {port}.")

    def close_all(self) -> None:
        for port in list(self._readers):
            self.close(port)

    def write(self, port: str, data: str) -> int:
        with self._lock:
            reader = self._readers.get(port)
        if not reader:
            raise SerialError(f"{port} is not open.")
        try:
            return int(reader.handle.write(data.encode("utf-8")) or 0)
        except Exception as exc:  # noqa: BLE001
            raise SerialError(f"Write to {port} failed: {exc}") from exc

    def status(self, port: str) -> dict[str, Any]:
        channel = self._channel(port)
        with self._lock:
            is_open = port in self._readers
        return {"port": port, "open": is_open, "baud": channel.baud, "state": channel.state if is_open else
                ("error" if channel.state == "error" else "closed"), "lines": channel.seq}

    def open_ports(self) -> dict[str, int]:
        with self._lock:
            return {port: reader.baud for port, reader in self._readers.items()}

    def recent(self, port: str, limit: int = 200, after_seq: int = 0) -> list[dict[str, Any]]:
        channel = self._channel(port)
        with self._lock:
            lines = [event for event in channel.lines if event["seq"] > after_seq]
        return lines[-limit:] if limit else lines

    def subscribe(self, port: str) -> tuple[asyncio.Queue, Any]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=5000)
        entry = (loop, queue)
        channel = self._channel(port)
        with self._lock:
            channel.subscribers.append(entry)

        def unsubscribe() -> None:
            with self._lock, contextlib.suppress(ValueError):
                channel.subscribers.remove(entry)

        return queue, unsubscribe

    @contextlib.contextmanager
    def released(self, reopen_attempts: int = 10, delay_s: float = 0.5) -> Iterator[dict[str, int]]:
        """Free every open port (for a flash), then reopen them in the background."""
        ports = self.open_ports()
        for port in ports:
            self.close(port, state="paused", text=f"Paused while the board is being flashed.")
        try:
            yield ports
        finally:
            if ports:
                threading.Thread(target=self._reopen, args=(ports, reopen_attempts, delay_s), daemon=True).start()

    def _reopen(self, ports: dict[str, int], attempts: int, delay_s: float) -> None:
        for port, baud in ports.items():
            for _ in range(max(1, attempts)):
                time.sleep(delay_s)  # the board resets and USB re-enumerates after upload
                try:
                    self.open(port, baud)
                    break
                except SerialError:
                    continue
            else:
                self._set_state(port, "error", f"Could not reopen {port} after flashing. Reconnect from the Serial tab.")

    async def collect(self, port: str, seconds: float, max_lines: int = 200) -> list[dict[str, Any]]:
        """Lines that arrive on an open port during the next `seconds`."""
        queue, unsubscribe = self.subscribe(port)
        lines: list[dict[str, Any]] = []
        deadline = time.monotonic() + max(0.0, seconds)
        try:
            while len(lines) < max_lines:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                if event.get("type") == "line":
                    lines.append(event)
        finally:
            unsubscribe()
        return lines


def _offer(queue: asyncio.Queue, event: dict[str, Any]) -> None:
    if queue.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()  # drop the oldest rather than block the reader
    queue.put_nowait(event)


manager = SerialManager()
