"""Parent-level aggregation of source-specific observer presence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .store import ObserverStore


@dataclass(frozen=True, slots=True)
class AggregatePresence:
    """Availability and literal presence result across configured observers."""

    available: bool
    is_connected: bool | None


def aggregate_presence(
    stores: Mapping[str, ObserverStore], client_id: str
) -> AggregatePresence:
    """Aggregate one MAC without treating a disconnected observer as absent.

    A positive observation is authoritative even if another observer is
    offline. Absence is authoritative only when every configured observer is
    available. An unknown observation remains unknown once all sources are
    available. With no configured observers, the result is unavailable.
    """
    if not stores:
        return AggregatePresence(available=False, is_connected=None)

    available_stores = [store for store in stores.values() if store.available]
    if any(
        (client := store.clients.get(client_id)) is not None
        and client.state == "present"
        for store in available_stores
    ):
        return AggregatePresence(available=True, is_connected=True)

    if any(
        (client := store.clients.get(client_id)) is not None
        and client.state == "unknown"
        for store in available_stores
    ):
        return AggregatePresence(available=True, is_connected=None)

    if not available_stores or len(available_stores) != len(stores):
        return AggregatePresence(available=False, is_connected=None)

    return AggregatePresence(available=True, is_connected=False)
