"""Bus de eventos Datastar SSE multi-canal y segmentado por vista."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from typing import Any

from datastar_py.sse import DatastarEvent
from datastar_py.sse import ServerSentEventGenerator as SSE


@dataclass(slots=True, eq=False)
class Subscriber:
    """Suscripción activa de un cliente SSE para un canal y vista concretos."""

    channel: str
    view: str
    queue: asyncio.Queue[DatastarEvent] = field(default_factory=lambda: asyncio.Queue(maxsize=64))


class EventBus:
    """Distribuye eventos SSE ligeros (`patch_signals` / `patch_elements`)."""

    def __init__(self) -> None:
        self._subscribers: set[Subscriber] = set()

    def subscribe(self, channel: str, view: str, *, maxsize: int = 64) -> Subscriber:
        """Registra un nuevo suscriptor SSE y devuelve su identificador."""
        sub = Subscriber(channel=channel, view=view, queue=asyncio.Queue(maxsize=maxsize))
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        """Da de baja un suscriptor SSE de forma idempotente."""
        self._subscribers.discard(sub)

    def subscriber_count(
        self,
        *,
        channel: str | None = None,
        view: str | None = None,
    ) -> int:
        """Cuenta los suscriptores activos que coinciden con el filtro dado."""
        return sum(
            1
            for sub in self._subscribers
            if (channel is None or sub.channel == channel) and (view is None or sub.view == view)
        )

    def _matches(
        self,
        sub: Subscriber,
        channels: set[str] | None,
        views: set[str] | None,
    ) -> bool:
        if channels is not None and sub.channel not in channels:
            return False
        if views is not None and sub.view not in views:
            return False
        return True

    def _enqueue_drop_oldest(self, sub: Subscriber, event: DatastarEvent) -> None:
        if sub.queue.full():
            try:
                sub.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            sub.queue.put_nowait(event)
        except asyncio.QueueFull:
            pass

    def publish(
        self,
        event: DatastarEvent,
        *,
        channels: set[str] | None = None,
        views: set[str] | None = None,
    ) -> int:
        """Encola un evento SSE para los suscriptores coincidentes (no-op si no hay)."""
        delivered = 0
        for sub in tuple(self._subscribers):
            if not self._matches(sub, channels, views):
                continue
            self._enqueue_drop_oldest(sub, event)
            delivered += 1
        return delivered

    def publish_signals(
        self,
        signals: dict[str, Any],
        *,
        channels: set[str] | None = None,
        views: set[str] | None = None,
    ) -> int:
        """Publica un `datastar-patch-signals` JSON ligero."""
        if self.subscriber_count() == 0:
            return 0
        return self.publish(SSE.patch_signals(signals), channels=channels, views=views)

    def publish_elements(
        self,
        html: str,
        *,
        channels: set[str] | None = None,
        views: set[str] | None = None,
    ) -> int:
        """Publica un `datastar-patch-elements` sobre un contenedor granular."""
        if self.subscriber_count() == 0:
            return 0
        return self.publish(SSE.patch_elements(html), channels=channels, views=views)

    async def stream(
        self,
        sub: Subscriber,
        initial_events: Sequence[DatastarEvent] = (),
        *,
        heartbeat_sec: float = 15.0,
    ) -> AsyncGenerator[DatastarEvent, None]:
        """Genera eventos para `DatastarResponse` asegurando baja en desconexión."""
        try:
            for event in initial_events:
                yield event
            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_sec)
                except TimeoutError:
                    continue
                yield event
        finally:
            self.unsubscribe(sub)
