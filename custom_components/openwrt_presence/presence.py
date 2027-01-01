"""Shared presence aggregation across independently configured observers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .models import PresenceState
from .store import ObserverStore

Listener = Callable[[str], None]


@dataclass(slots=True)
class _Observer:
    """One registered observer and its store subscriptions."""

    store: ObserverStore
    unsubscribers: list[Callable[[], None]] = field(default_factory=list)


class PresenceCoordinator:
    """Aggregate Wi-Fi presence by MAC without coupling config entries.

    Each config entry continues to own its connection manager and ObserverStore.
    This coordinator only combines their authoritative presence observations.
    """

    def __init__(self) -> None:
        self._observers: dict[str, _Observer] = {}
        self._listeners: set[Listener] = set()

    @property
    def observers(self) -> dict[str, ObserverStore]:
        """Return registered observer stores keyed by stable observer ID."""
        return {observer_id: observer.store for observer_id, observer in self._observers.items()}

    @property
    def client_ids(self) -> set[str]:
        """Return every client currently or previously known by a source."""
        return {
            client_id
            for observer in self._observers.values()
            for client_id in observer.store.clients
        }

    def register(self, observer_id: str, store: ObserverStore) -> None:
        """Register one observer store and listen for its state changes."""
        self.unregister(observer_id)
        observer = _Observer(store=store)
        observer.unsubscribers.extend(
            (
                store.subscribe_new_clients(
                    lambda client_id: self._on_new_client(observer_id, client_id)
                ),
                store.subscribe_availability(lambda: self._notify_all()),
            )
        )
        for client_id in store.clients:
            observer.unsubscribers.append(
                store.subscribe_client(
                    client_id, lambda client_id=client_id: self._notify(client_id)
                )
            )
        self._observers[observer_id] = observer

    def unregister(self, observer_id: str) -> None:
        """Remove one observer and its contributions, preserving other sources."""
        observer = self._observers.pop(observer_id, None)
        if observer is None:
            return
        for unsubscribe in observer.unsubscribers:
            unsubscribe()
        for client_id in observer.store.clients:
            self._notify(client_id)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Subscribe to aggregate client changes; receives the affected MAC ID."""
        self._listeners.add(listener)

        def unsubscribe() -> None:
            self._listeners.discard(listener)

        return unsubscribe

    def state(self, client_id: str) -> PresenceState:
        """Return aggregate state, ignoring stale presence from unavailable sources."""
        if not self._observers:
            return "unknown"

        saw_unknown = False
        saw_source = False
        for observer in self._observers.values():
            store = observer.store
            client = store.clients.get(client_id)
            if client is None:
                if not store.available:
                    saw_unknown = True
                continue
            saw_source = True
            if not store.available:
                saw_unknown = True
            elif client.state == "present":
                return "present"
            elif client.state == "unknown":
                saw_unknown = True

        if saw_unknown:
            return "unknown"
        if saw_source or self._observers:
            return "absent"
        return "unknown"

    def _on_new_client(self, observer_id: str, client_id: str) -> None:
        observer = self._observers.get(observer_id)
        if observer is not None:
            observer.unsubscribers.append(
                observer.store.subscribe_client(
                    client_id, lambda client_id=client_id: self._notify(client_id)
                )
            )

    def _notify(self, client_id: str) -> None:
        for listener in tuple(self._listeners):
            listener(client_id)

    def _notify_all(self) -> None:
        for client_id in self.client_ids:
            self._notify(client_id)
