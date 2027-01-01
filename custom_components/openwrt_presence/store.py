"""In-memory observer state and targeted subscriptions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from homeassistant.core import callback

from .models import Client, Snapshot

Listener = Callable[[], None]
NewClientListener = Callable[[str], None]


@dataclass(slots=True)
class ObserverStore:
    """Authoritative state for one observer config entry."""

    clients: dict[str, Client] = field(default_factory=dict)
    stream_epoch: str | None = None
    sequence: int | None = None
    available: bool = False
    metadata_observed_at: dict[str, dict[str, datetime]] = field(default_factory=dict)
    metadata_values: dict[str, dict[str, str]] = field(default_factory=dict)
    _client_listeners: dict[str, set[Listener]] = field(default_factory=dict)
    _availability_listeners: set[Listener] = field(default_factory=set)
    _new_client_listeners: set[NewClientListener] = field(default_factory=set)

    @callback
    def apply_snapshot(
        self,
        snapshot: Snapshot,
        *,
        available: bool,
        observed_at: datetime | None = None,
    ) -> None:
        """Atomically replace state and notify only changed clients."""
        previous = self.clients
        previous_metadata_times = {
            client_id: dict(fields)
            for client_id, fields in self.metadata_observed_at.items()
        }
        current = {client.id: client for client in snapshot.clients}
        observed_at = observed_at or datetime.now(UTC)
        for client_id, client in current.items():
            self._record_metadata(client_id, client, observed_at)
        for client_id in previous.keys() - current.keys():
            self.metadata_observed_at.pop(client_id, None)
            self.metadata_values.pop(client_id, None)
        self.clients = current
        self.stream_epoch = snapshot.stream_epoch
        self.sequence = snapshot.sequence

        for client_id in current.keys() - previous.keys():
            for listener in tuple(self._new_client_listeners):
                listener(client_id)

        changed_ids = {
            client_id
            for client_id in current.keys() | previous.keys()
            if (
                current.get(client_id) != previous.get(client_id)
                or self.metadata_observed_at.get(client_id, {})
                != previous_metadata_times.get(client_id, {})
            )
        }
        for client_id in changed_ids:
            self._notify_client(client_id)
        self.set_available(available)

    @callback
    def update_client(
        self, client: Client, sequence: int, *, observed_at: datetime | None = None
    ) -> None:
        """Apply one validated event immediately."""
        is_new = client.id not in self.clients
        changed = self.clients.get(client.id) != client
        previous_metadata_times = dict(self.metadata_observed_at.get(client.id, {}))
        self._record_metadata(client.id, client, observed_at or datetime.now(UTC))
        self.clients[client.id] = client
        self.sequence = sequence
        if is_new:
            for listener in tuple(self._new_client_listeners):
                listener(client.id)
        if (
            changed
            or self.metadata_observed_at.get(client.id, {}) != previous_metadata_times
        ):
            self._notify_client(client.id)

    @callback
    def remove_client(self, client_id: str, sequence: int) -> None:
        """Remove evicted source state while retaining registry identity."""
        if self.clients.pop(client_id, None) is not None:
            self.metadata_observed_at.pop(client_id, None)
            self.metadata_values.pop(client_id, None)
            self._notify_client(client_id)
        self.sequence = sequence

    @callback
    def advance(self, sequence: int) -> None:
        """Advance after a known event without client state data."""
        self.sequence = sequence

    @callback
    def set_available(self, available: bool) -> None:
        """Set transport integrity availability."""
        if self.available == available:
            return
        self.available = available
        for listener in tuple(self._availability_listeners):
            listener()

    @callback
    def subscribe_client(
        self, client_id: str, listener: Listener
    ) -> Callable[[], None]:
        """Subscribe to changes for one client."""
        listeners = self._client_listeners.setdefault(client_id, set())
        listeners.add(listener)

        @callback
        def unsubscribe() -> None:
            listeners.discard(listener)
            if not listeners:
                self._client_listeners.pop(client_id, None)

        return unsubscribe

    @callback
    def subscribe_availability(self, listener: Listener) -> Callable[[], None]:
        """Subscribe to observer availability."""
        self._availability_listeners.add(listener)
        return lambda: self._availability_listeners.discard(listener)

    @callback
    def subscribe_new_clients(self, listener: NewClientListener) -> Callable[[], None]:
        """Subscribe to dynamically observed clients."""
        self._new_client_listeners.add(listener)
        return lambda: self._new_client_listeners.discard(listener)

    @callback
    def _record_metadata(
        self, client_id: str, client: Client, observed_at: datetime
    ) -> None:
        """Retain the latest non-empty value and receipt time per field."""
        fields = self.metadata_observed_at.setdefault(client_id, {})
        values = self.metadata_values.setdefault(client_id, {})
        if client.hostname:
            fields["hostname"] = observed_at
            values["hostname"] = client.hostname
        if client.ip_address:
            fields["ip_address"] = observed_at
            values["ip_address"] = client.ip_address

    @callback
    def _notify_client(self, client_id: str) -> None:
        for listener in tuple(self._client_listeners.get(client_id, ())):
            listener()
