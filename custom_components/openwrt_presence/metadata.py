"""Source-aware selection of client hostname and IP metadata."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

Candidate = tuple[str, str, datetime]

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .store import ObserverStore


@dataclass(frozen=True, slots=True)
class ClientMetadata:
    """Best-known metadata and the observer that supplied each field."""

    hostname: str | None = None
    ip_address: str | None = None
    hostname_source: str | None = None
    ip_address_source: str | None = None
    hostname_observed_at: datetime | None = None
    ip_address_observed_at: datetime | None = None


def select_client_metadata(
    stores: Mapping[str, ObserverStore],
    client_id: str,
    *,
    preferred_source: str | None = None,
) -> ClientMetadata:
    """Select the newest non-empty value per field, preferring a local source.

    A source-specific tracker uses its own observer's value when present and
    falls back to the newest value from another observer when locally absent.
    Global trackers always select the newest valid value across all observers.
    """
    hostname_candidates: list[Candidate] = []
    ip_candidates: list[Candidate] = []
    for source, store in stores.items():
        client = store.clients.get(client_id)
        if client is None:
            continue
        if client.hostname:
            observed = store.hostname_observed_at.get(client_id)
            if observed is not None:
                hostname_candidates.append((source, client.hostname, observed))
        if client.ip_address:
            observed = store.ip_address_observed_at.get(client_id)
            if observed is not None:
                ip_candidates.append((source, client.ip_address, observed))

    def choose(candidates: list[Candidate]) -> Candidate | None:
        if preferred_source is not None:
            local = [item for item in candidates if item[0] == preferred_source]
            if local:
                return local[0]
        return max(candidates, key=lambda item: item[2], default=None)

    hostname = choose(hostname_candidates)
    ip_address = choose(ip_candidates)
    return ClientMetadata(
        hostname=hostname[1] if hostname else None,
        ip_address=ip_address[1] if ip_address else None,
        hostname_source=hostname[0] if hostname else None,
        ip_address_source=ip_address[0] if ip_address else None,
        hostname_observed_at=hostname[2] if hostname else None,
        ip_address_observed_at=ip_address[2] if ip_address else None,
    )
