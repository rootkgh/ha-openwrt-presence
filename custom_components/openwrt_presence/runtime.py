"""Typed parent-entry and observer runtime data."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigSubentry

from .api import ObserverClient
from .manager import ConnectionManager
from .models import ObserverInfo
from .store import ObserverStore


@dataclass(slots=True)
class ObserverRuntimeData:
    """Runtime resources owned by one observer subentry."""

    subentry: ConfigSubentry
    client: ObserverClient
    manager: ConnectionManager
    store: ObserverStore
    info: ObserverInfo


@dataclass(slots=True)
class OpenWrtPresenceRuntimeData:
    """Runtime resources shared by one parent config entry."""

    observers: dict[str, ObserverRuntimeData]
    legacy_store: ObserverStore | None = None
    legacy_manager: ConnectionManager | None = None
    legacy_client: ObserverClient | None = None
    legacy_info: ObserverInfo | None = None

    @property
    def stores(self) -> dict[str, ObserverStore]:
        """Return all active observer stores keyed by subentry ID."""
        return {
            subentry_id: observer.store
            for subentry_id, observer in self.observers.items()
        }
