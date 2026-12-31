"""Typed runtime resources for one parent entry and its AP observers."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigSubentry

from .api import ObserverClient
from .manager import ConnectionManager
from .models import ObserverInfo
from .store import ObserverStore


@dataclass(slots=True)
class ObserverRuntimeData:
    """Resources owned by one observer subentry."""

    subentry: ConfigSubentry
    client: ObserverClient
    manager: ConnectionManager
    store: ObserverStore
    info: ObserverInfo


@dataclass(slots=True)
class OpenWrtPresenceRuntimeData:
    """All independent observers managed by one parent config entry."""

    observers: dict[str, ObserverRuntimeData]

    @property
    def stores(self) -> dict[str, ObserverStore]:
        """Return observer stores keyed by subentry ID."""
        return {
            subentry_id: observer.store
            for subentry_id, observer in self.observers.items()
        }
