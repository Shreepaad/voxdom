"""CLI-side client for the engine socket."""
from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from .framing import JSON, SOCKET_PATH, Conn


class EngineClient:
    def __init__(self, conn: Conn):
        self.conn = conn

    @classmethod
    async def connect(cls, role: str = "cli") -> "EngineClient":
        reader, writer = await asyncio.open_unix_connection(str(SOCKET_PATH), limit=64 * 1024 * 1024)
        conn = Conn(reader, writer)
        await conn.send({"type": "hello", "role": role, "version": 1})
        ftype, payload = await asyncio.wait_for(conn.recv(), 600)
        return cls(conn)

    async def ask(self, request: str, auto_confirm: bool = False, target: str = "auto",
                  app: str | None = None) -> AsyncIterator[dict]:
        msg = {"type": "ask", "request": request, "auto_confirm": auto_confirm, "target": target}
        if app:
            msg["app"] = app
        await self.conn.send(msg)
        while True:
            ftype, payload = await self.conn.recv()
            if ftype == JSON:
                yield json.loads(payload)

    async def confirm(self, ok: bool) -> None:
        await self.conn.send({"type": "confirm", "ok": ok})

    async def close(self) -> None:
        await self.conn.close()
