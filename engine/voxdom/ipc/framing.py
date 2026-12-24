"""Frame codec shared by the engine server and the CLI client."""
from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path

JSON = 0x01   # the only frame type
SOCKET_PATH = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom")) / "voxdom.sock"
MAX_FRAME = 64 * 1024 * 1024


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    head = await reader.readexactly(5)
    ftype, length = head[0], struct.unpack(">I", head[1:])[0]
    if length > MAX_FRAME:
        raise ValueError(f"frame too large: {length}")
    return ftype, await reader.readexactly(length)


def encode_json(obj: dict) -> bytes:
    payload = json.dumps(obj, ensure_ascii=False).encode()
    return bytes([JSON]) + struct.pack(">I", len(payload)) + payload


class Conn:
    """A framed connection with a write lock."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self._lock = asyncio.Lock()
        self.closed = False

    async def send(self, obj: dict) -> None:
        data = encode_json(obj)
        if self.closed:
            return
        async with self._lock:
            try:
                self.writer.write(data)
                await self.writer.drain()
            except (ConnectionError, RuntimeError):
                self.closed = True

    async def recv(self) -> tuple[int, bytes]:
        return await read_frame(self.reader)

    async def close(self) -> None:
        self.closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
