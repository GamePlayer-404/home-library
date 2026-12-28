"""Server-Sent Events (SSE) pub/sub broker for real-time PC <-> Mobile sync."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any


class EventBroker:
    """Lightweight in-memory SSE broker safe for concurrent desktop + mobile clients."""

    def __init__(self, heartbeat_seconds: float = 20.0) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, str]]] = set()
        self._heartbeat_seconds = heartbeat_seconds

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        """Broadcast an event to all connected SSE subscribers without blocking."""
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        dead: list[asyncio.Queue[tuple[str, str]]] = []
        for q in list(self._subscribers):
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait((event, payload))
            except Exception:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    async def subscribe(self) -> AsyncGenerator[str, None]:
        """Yield formatted SSE frames for a single client connection."""
        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=128)
        self._subscribers.add(queue)
        try:
            yield 'event: connected\ndata: {"status":"ok"}\n\n'
            while True:
                try:
                    event, payload = await asyncio.wait_for(
                        queue.get(), timeout=self._heartbeat_seconds
                    )
                    yield f"event: {event}\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            self._subscribers.discard(queue)


broker = EventBroker()
