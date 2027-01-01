"""In-memory observer state and targeted subscriptions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime

from homeassistant.core import callback

from .models import Client, Snapshot

Listener = Callable[[], None]
NewClientListener = Callable[[str], None]


@dataclass(slots=True)
class ObserverStore:
    """Authoritative state for one observer config entry."""

    clients: dict[str, Client] = field(default_factory=dict)
    hostname_observed_at: dict[str, datetime] = field(default_factory=dict)
    ip_address_observed_at: dict[str, datetime] = field(default_factory=dict)
    stream_epoch: str | None = None
    sequence: int | None = None
    available: bool = False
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
        metadata_time = observed_at or snapshot.generated_at
        previous = self.clients
        previous_hostname_times = self.hostname_observed_at
        previous_ip_address_times = self.ip_address_observed_at
        current: dict[str, Client] = {}
        hostname_times: dict[str, datetime] = {}
        ip_address_times: dict[str, datetime] = {}
        for client in snapshot.clients:
            old = previous.get(client.id)
            hostname = client.hostname or (old.hostname if old else None)
            ip_address = client.ip_address or (old.ip_address if old else None)
            current[client.id] = replace(
                client, hostname=hostname, ip_address=ip_address
            )
            if client.hostname:
                hostname_times[client.id] = metadata_time
            elif old and old.hostname and client.id in self.hostname_observed_at:
                hostname_times[client.id] = self.hostname_observed_at[client.id]
            if client.ip_address:
                ip_address_times[client.id] = metadata_time
            elif old and old.ip_address and client.id in self.ip_address_observed_at:
                ip_address_times[client.id] = self.ip_address_observed_at[client.id]
        self.clients = current
        self.hostname_observed_at = hostname_times
        self.ip_address_observed_at = ip_address_times
        self.stream_epoch = snapshot.stream_epoch
        self.sequence = snapshot.sequence

        for client_id in current.keys() - previous.keys():
            for listener in tuple(self._new_client_listeners):
                listener(client_id)

        changed_ids = {
            client_id
            for client_id in current.keys() | previous.keys()
            if current.get(client_id) != previous.get(client_id)
            or hostname_times.get(client_id)
            != previous_hostname_times.get(client_id)
            or ip_address_times.get(client_id)
            != previous_ip_address_times.get(client_id)
        }
        for client_id in changed_ids:
            self._notify_client(client_id)
        self.set_available(available)

    @callback
    def update_client(
        self, client: Client, sequence: int, observed_at: datetime | None = None
    ) -> None:
        """Apply one event while retaining metadata when this source sends blanks."""
        previous = self.clients.get(client.id)
        if previous is not None:
            client = replace(
                client,
                hostname=client.hostname or previous.hostname,
                ip_address=client.ip_address or previous.ip_address,
            )
        timestamp = observed_at or client.last_seen_at
        if client.hostname and (
            previous is None or client.hostname != previous.hostname
        ):
            self.hostname_observed_at[client.id] = timestamp
        elif client.hostname and client.id not in self.hostname_observed_at:
            self.hostname_observed_at[client.id] = timestamp
        if client.ip_address and (
            previous is None or client.ip_address != previous.ip_address
        ):
            self.ip_address_observed_at[client.id] = timestamp
        elif client.ip_address and client.id not in self.ip_address_observed_at:
            self.ip_address_observed_at[client.id] = timestamp
        is_new = previous is None
        changed = previous != client
        self.clients[client.id] = client
        self.sequence = sequence
        if is_new:
            for listener in tuple(self._new_client_listeners):
                listener(client.id)
        if changed:
            self._notify_client(client.id)

    @callback
    def remove_client(self, client_id: str, sequence: int) -> None:
        """Remove evicted source state while retaining registry identity."""
        if self.clients.pop(client_id, None) is not None:
            self.hostname_observed_at.pop(client_id, None)
            self.ip_address_observed_at.pop(client_id, None)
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
    def _notify_client(self, client_id: str) -> None:
        for listener in tuple(self._client_listeners.get(client_id, ())):
            listener()
