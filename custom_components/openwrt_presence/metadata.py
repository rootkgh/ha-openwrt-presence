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
    """Select newest non-empty fields, preferring local values when requested."""
    selected: dict[str, tuple[str, str, datetime] | None] = {
        "hostname": None,
        "ip_address": None,
    }

    for observer_id, store in coordinator.observers.items():
        values = store.metadata_values.get(client_id, {})
        observed = store.metadata_observed_at.get(client_id, {})
        for field in ("hostname", "ip_address"):
            value = values.get(field)
            timestamp = observed.get(field)
            current = selected[field]
            if (
                value
                and timestamp is not None
                and (current is None or timestamp > current[2])
            ):
                selected[field] = (value, observer_id, timestamp)

    if preferred_observer is not None:
        preferred_store = coordinator.observers.get(preferred_observer)
        if preferred_store is not None:
            values = preferred_store.metadata_values.get(client_id, {})
            observed = preferred_store.metadata_observed_at.get(client_id, {})
            for field in ("hostname", "ip_address"):
                value = values.get(field)
                timestamp = observed.get(field)
                if value and timestamp is not None:
                    selected[field] = (value, preferred_observer, timestamp)

    hostname = selected["hostname"]
    ip_address = selected["ip_address"]
    return ClientMetadata(
        hostname=hostname[0] if hostname else None,
        ip_address=ip_address[0] if ip_address else None,
        hostname_source=hostname[1] if hostname else None,
        ip_address_source=ip_address[1] if ip_address else None,
        hostname_observed_at=hostname[2] if hostname else None,
        ip_address_observed_at=ip_address[2] if ip_address else None,
    )
