"""Bounded MQTT 5 test transport for the isolated load runner."""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from dataclasses import dataclass

from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

HOST = "127.0.0.1"
CONNECT_SECONDS = 6
KEEPALIVE = 10
PING_TIMEOUT = 4


def _field(value: str) -> bytes:
    data = value.encode()
    return len(data).to_bytes(2, "big") + data


def _packet(header: int, body: bytes) -> bytes:
    size = len(body)
    length = bytearray()
    while size >= 128:
        length.append((size % 128) | 128)
        size //= 128
    length.append(size)
    return bytes([header]) + bytes(length) + body


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = (await reader.readexactly(1))[0]
    size = 0
    for shift in (0, 7, 14, 21):
        digit = (await reader.readexactly(1))[0]
        size += (digit & 127) << shift
        if digit < 128:
            if size <= 16_384:
                return header, await reader.readexactly(size)
            break
    raise ValueError("invalid or oversized MQTT response")


@dataclass(slots=True)
class Transmission:
    offered_at: float | None = None
    offered_epoch: float | None = None
    write_finished_at: float | None = None
    puback_at: float | None = None
    reason: int | None = None
    error: str | None = None


class LoadClient:
    """Clean sessions, no subscriptions, no automatic reconnect or retry."""

    def __init__(self, client_id: str) -> None:
        self.client_id = client_id
        self.started_at: float | None = None
        self.connected_at: float | None = None
        self.failed_at: float | None = None
        self.closed_at: float | None = None
        self.error: str | None = None
        self.errno: int | None = None
        self.connack_reason: int | None = None
        self.disconnect_reason: int | None = None
        self.confirmed_ping_sent_at: float | None = None
        self.pending: dict[int, Transmission] = {}
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._mid = 0
        self._inflight = 32
        self._max_packet = 268_435_455
        self._max_qos = 2
        self._ping_interval = KEEPALIVE / 2
        self._next_ping = 0.0
        self._ping_sent_at: float | None = None

    @property
    def active(self) -> bool:
        return self.connected_at is not None and self.failed_at is None and self.closed_at is None

    async def connect(self, username: str, password: str) -> None:
        self.started_at = time.monotonic()
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                reader, self._writer = await asyncio.open_connection(HOST, 1883)
                body = (
                    b"\x00\x04MQTT\x05\xc2"
                    + KEEPALIVE.to_bytes(2, "big")
                    + b"\x00"
                    + _field(self.client_id)
                    + _field(username)
                    + _field(password)
                )
                self._writer.write(_packet(0x10, body))
                header, reply = await _read_packet(reader)
                if header != 0x20 or len(reply) < 3 or reply[0] != 0:
                    raise ValueError("expected a clean-session CONNACK")
                self.connack_reason = reply[1]
                if self.connack_reason != 0:
                    raise ValueError(f"CONNACK reason {self.connack_reason:#04x}")
                properties = Properties(PacketTypes.CONNACK)  # type: ignore[no-untyped-call]
                properties.unpack(reply[2:])  # type: ignore[no-untyped-call]
                self._inflight = min(self._inflight, getattr(properties, "ReceiveMaximum", 65535))
                self._max_packet = getattr(properties, "MaximumPacketSize", self._max_packet)
                self._max_qos = getattr(properties, "MaximumQoS", self._max_qos)
                keepalive = getattr(properties, "ServerKeepAlive", KEEPALIVE) or KEEPALIVE
                self._ping_interval = min(KEEPALIVE, keepalive) / 2
                self.connected_at = time.monotonic()
                self._next_ping = self.connected_at + self._ping_interval
                self._reader_task = asyncio.create_task(self._receive(reader))
        except Exception as error:
            self.fail(error)

    def fail(self, error: Exception) -> None:
        if self.failed_at is not None:
            return
        self.failed_at = time.monotonic()
        self.error = f"{type(error).__name__}: {error}"
        self.errno = error.errno if isinstance(error, OSError) else None
        if self._writer is not None:
            self._writer.close()
        for tx in self.pending.values():
            tx.error = "connection_lost_before_puback"
        self.pending.clear()

    def tick(self, now: float) -> None:
        writer = self._writer
        if not self.active or writer is None:
            return
        try:
            if self._ping_sent_at is not None:
                if now - self._ping_sent_at >= PING_TIMEOUT:
                    raise TimeoutError("PINGRESP deadline")
            elif now >= self._next_ping:
                writer.write(b"\xc0\x00")
                self._ping_sent_at = now
                self._next_ping = now + self._ping_interval
        except OSError as error:
            self.fail(error)

    def publish(self, topic: str, body: bytes, deadline: float) -> Transmission:
        writer = self._writer
        if not self.active or writer is None or writer.is_closing():
            return Transmission(error="not_connected")
        mid = self._mid % 65535 + 1
        if (
            len(self.pending) >= self._inflight
            or mid in self.pending
            or writer.transport.get_write_buffer_size() >= 65_536
        ):
            return Transmission(error="client_backpressure")
        # MQTT 5 QoS 1, no retain, no topic alias or other PUBLISH properties.
        packet = _packet(0x32, _field(topic) + mid.to_bytes(2, "big") + b"\x00" + body)
        if self._max_qos < 1 or len(packet) > self._max_packet:
            return Transmission(error="broker_negotiated_limit")
        now = time.monotonic()
        if now >= deadline:
            return Transmission(error="scheduler_miss")
        epoch = time.time()
        try:
            writer.write(packet)
        except OSError as error:
            self.fail(error)
            return Transmission(error="socket_write_failed")
        tx = Transmission(offered_at=now, offered_epoch=epoch, write_finished_at=time.monotonic())
        self._mid = mid
        self.pending[mid] = tx
        return tx

    async def _receive(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                header, body = await _read_packet(reader)
                if header == 0x40 and len(body) >= 2:
                    mid = int.from_bytes(body[:2], "big")
                    tx = self.pending.pop(mid, None)
                    if tx is None:
                        raise ValueError("PUBACK for a packet not in flight")
                    tx.puback_at = time.monotonic()
                    tx.reason = body[2] if len(body) >= 3 else 0
                    if tx.reason != 0:
                        tx.error = f"puback_reason_{tx.reason:#04x}"
                elif header == 0xD0 and not body and self._ping_sent_at is not None:
                    self.confirmed_ping_sent_at = self._ping_sent_at
                    self._ping_sent_at = None
                elif header == 0xE0:
                    self.disconnect_reason = body[0] if body else 0
                    raise ValueError(f"broker DISCONNECT reason {self.disconnect_reason:#04x}")
                else:
                    raise ValueError(f"unexpected MQTT packet {header:#04x}")
        except (OSError, EOFError, ValueError) as error:
            self.fail(error)

    async def close(self) -> None:
        was_active = self.active
        self.closed_at = time.monotonic()
        if self._reader_task is not None:
            self._reader_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._reader_task
        for tx in self.pending.values():
            tx.error = "puback_deadline"
        self.pending.clear()
        if self._writer is not None:
            if was_active and not self._writer.is_closing():
                with suppress(OSError):
                    self._writer.write(b"\xe0\x00")
            self._writer.close()
            try:
                await asyncio.wait_for(self._writer.wait_closed(), timeout=2)
            except TimeoutError as error:
                self._writer.transport.abort()
                self.fail(error)
            except OSError:
                self._writer.transport.abort()
