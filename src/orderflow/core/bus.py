"""In-process async event bus.

Each subscriber gets its own bounded queue, so a slow consumer (e.g. the DB writer)
cannot stall a fast one (e.g. the footprint builder). When a queue is full the configured
policy applies: ``drop_oldest`` keeps the system real-time and counts the drops;
``block`` applies backpressure all the way to the websocket reader.

Backtests do not use this bus. They call the same handlers synchronously in timestamp
order, which keeps replays deterministic.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from orderflow.core.config import OverflowPolicy

log = logging.getLogger(__name__)


@dataclass
class Subscription:
    name: str
    event_type: type
    queue: asyncio.Queue[Any]
    dropped: int = field(default=0)


class EventBus:
    def __init__(self, queue_size: int, policy: OverflowPolicy) -> None:
        self._queue_size = queue_size
        self._policy = policy
        self._subs: dict[type, list[Subscription]] = defaultdict(list)

    def subscribe(self, event_type: type, name: str) -> Subscription:
        sub = Subscription(name, event_type, asyncio.Queue(maxsize=self._queue_size))
        self._subs[event_type].append(sub)
        return sub

    async def publish(self, event: object) -> None:
        for sub in self._subs.get(type(event), ()):
            if self._policy is OverflowPolicy.BLOCK:
                await sub.queue.put(event)
                continue
            if sub.queue.full():
                sub.queue.get_nowait()
                sub.dropped += 1
                if sub.dropped == 1 or sub.dropped % 1000 == 0:
                    log.warning(
                        "subscriber %s overflowing: %d events dropped", sub.name, sub.dropped
                    )
            sub.queue.put_nowait(event)

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            sub.name: {"queued": sub.queue.qsize(), "dropped": sub.dropped}
            for subs in self._subs.values()
            for sub in subs
        }
