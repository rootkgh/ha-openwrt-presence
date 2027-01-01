"""Shared presence aggregation across independently configured observers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .models import PresenceState
from .store import ObserverStore

Listener = Callable[[str], None]
AddGlobalClient = Callable[[str], None]


@dataclass(slots=True)
class _Observer:
    """One registered observer and its store subscriptions."""

    store: ObserverStore
    unsubscribers: list[Callable[[], None]] = field(default_factory=list)


class PresenceCoordinator:
    """Aggregate Wi-Fi presence and elect one config entry to host global entities."""

    def __init__(self) -> None:
        self._observers: dict[str, _Observer] = {}
        self._known_client_ids: set[str] = set()
        self._listeners: set[Listener] = set()
        self._global_platforms: dict[str, AddGlobalClient] = {}
        self._global_platform_enabled: dict[str, bool] = {}
        self._global_owner: str | None = None
        self._global_enabled = False

    @property
    def observers(self) -> dict[str, ObserverStore]:
        """Return registered observer stores keyed by stable observer ID."""
        return {
            observer_id: observer.store
            for observer_id, observer in self._observers.items()
        }

    @property
    def client_ids(self) -> set[str]:
        """Return every client currently known by at least one source."""
        return {
            client_id
            for observer in self._observers.values()
            for client_id in observer.store.clients
        }

    @property
    def known_client_ids(self) -> set[str]:
        """Return all MACs seen during this coordinator lifetime."""
        return set(self._known_client_ids)

    def remember_client_ids(self, client_ids: set[str]) -> None:
        """Restore known MAC identities from the Home Assistant entity registry."""
        self._known_client_ids.update(client_ids)

    @property
    def global_enabled(self) -> bool:
        """Return whether any observer has opted into new Global trackers."""
        return self._global_enabled

    @property
    def available(self) -> bool:
        """Return whether at least one observer can currently provide state."""
        return any(observer.store.available for observer in self._observers.values())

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
            observer.unsubscribers.append(self._subscribe_client(store, client_id))
        self._observers[observer_id] = observer
        self._known_client_ids.update(store.clients)
        self._notify_all()

    def unregister(self, observer_id: str) -> None:
        """Remove one observer and its contributions, preserving other sources."""
        observer = self._observers.pop(observer_id, None)
        if observer is None:
            return
        for unsubscribe in observer.unsubscribers:
            unsubscribe()
        self._notify_all()

    def register_global_platform(
        self, platform_id: str, add_client: AddGlobalClient, *, enabled: bool
    ) -> Callable[[], None]:
        """Elect one loaded config-entry platform to host global trackers."""
        self._global_platforms[platform_id] = add_client
        self._global_platform_enabled[platform_id] = enabled
        self._global_enabled = self._global_enabled or enabled
        if self._global_owner is None and enabled:
            self._global_owner = platform_id
            for client_id in sorted(self.known_client_ids):
                add_client(client_id)

        def unsubscribe() -> None:
            self.unregister_global_platform(platform_id)

        return unsubscribe

    def unregister_global_platform(self, platform_id: str) -> None:
        """Transfer global entity ownership when its config-entry platform unloads."""
        self._global_platforms.pop(platform_id, None)
        self._global_platform_enabled.pop(platform_id, None)
        if self._global_owner != platform_id:
            return
        enabled_owners = [
            candidate
            for candidate, is_enabled in self._global_platform_enabled.items()
            if is_enabled
        ]
        self._global_owner = next(iter(enabled_owners or self._global_platforms), None)
        if not self._global_platforms:
            self._global_enabled = False
        callback = (
            self._global_platforms.get(self._global_owner)
            if self._global_owner is not None
            else None
        )
        if callback is not None:
            for client_id in sorted(self.known_client_ids):
                callback(client_id)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Subscribe to aggregate client changes; receives the affected MAC ID."""
        self._listeners.add(listener)

        def unsubscribe() -> None:
            self._listeners.discard(listener)

        return unsubscribe

    def state(self, client_id: str) -> PresenceState:
        """Return present if any AP sees the client, absent only if all are healthy."""
        if not self._observers:
            return "unknown"

        saw_unknown = False
        for observer in self._observers.values():
            store = observer.store
            client = store.clients.get(client_id)
            if not store.available:
                saw_unknown = True
                continue
            if client is not None and client.state == "present":
                return "present"
            if client is not None and client.state == "unknown":
                saw_unknown = True

        if saw_unknown:
            return "unknown"
        return "absent"

    def _on_new_client(self, observer_id: str, client_id: str) -> None:
        observer = self._observers.get(observer_id)
        if observer is not None:
            observer.unsubscribers.append(
                self._subscribe_client(observer.store, client_id)
            )

    def _subscribe_client(
        self, store: ObserverStore, client_id: str
    ) -> Callable[[], None]:
        """Subscribe to one client's state without an untyped closure."""

        def client_changed() -> None:
            self._notify(client_id)

        return store.subscribe_client(client_id, client_changed)

    def _notify(self, client_id: str) -> None:
        self._known_client_ids.add(client_id)
        for listener in tuple(self._listeners):
            listener(client_id)
        if self._global_owner is not None:
            callback = self._global_platforms.get(self._global_owner)
            if callback is not None:
                callback(client_id)

    def _notify_all(self) -> None:
        for client_id in self.known_client_ids:
            self._notify(client_id)
