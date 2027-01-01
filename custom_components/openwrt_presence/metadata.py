"""Select client metadata across independent observer stores."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .presence import PresenceCoordinator


@dataclass(frozen=True, slots=True)
class ClientMetadata:
    """Merged metadata and provenance for one MAC address."""

    hostname: str | None
    ip_address: str | None
    hostname_source: str | None
    ip_address_source: str | None
    hostname_observed_at: datetime | None
    ip_address_observed_at: datetime | None


def select_client_metadata(
    coordinator: PresenceCoordinator,
    client_id: str,
    *,
    preferred_observer: str | None = None,
) -> ClientMetadata:
    """Select each non-empty field independently, optionally preferring one AP."""
    hostname: tuple[str, str, datetime] | None = None
    ip_address: tuple[str, str, datetime] | None = None

    for observer_id, observer in coordinator.observers.items():
        client = observer.clients.get(client_id)
        if client is None:
            continue
        observed = observer.metadata_observed_at.get(client_id, {})
        if client.hostname:
            candidate = (client.hostname, observer_id, observed.get("hostname"))
            if candidate[2] is not None and (
                hostname is None or candidate[2] > hostname[2]
            ):
                hostname = candidate
        if client.ip_address:
            candidate = (client.ip_address, observer_id, observed.get("ip_address"))
            if candidate[2] is not None and (
                ip_address is None or candidate[2] > ip_address[2]
            ):
                ip_address = candidate

    if preferred_observer is not None:
        preferred = coordinator.observers.get(preferred_observer)
        client = preferred.clients.get(client_id) if preferred else None
        observed = (
            preferred.metadata_observed_at.get(client_id, {}) if preferred else {}
        )
        if client is not None:
            if client.hostname and observed.get("hostname") is not None:
                hostname = (
                    client.hostname,
                    preferred_observer,
                    observed["hostname"],
                )
            if client.ip_address and observed.get("ip_address") is not None:
                ip_address = (
                    client.ip_address,
                    preferred_observer,
                    observed["ip_address"],
                )

    return ClientMetadata(
        hostname=hostname[0] if hostname else None,
        ip_address=ip_address[0] if ip_address else None,
        hostname_source=hostname[1] if hostname else None,
        ip_address_source=ip_address[1] if ip_address else None,
        hostname_observed_at=hostname[2] if hostname else None,
        ip_address_observed_at=ip_address[2] if ip_address else None,
    )
