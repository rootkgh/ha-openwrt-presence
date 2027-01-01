"""Tests for cross-observer metadata selection."""

from datetime import UTC, datetime, timedelta

from custom_components.openwrt_presence.metadata import select_client_metadata
from custom_components.openwrt_presence.models import parse_client, parse_snapshot
from custom_components.openwrt_presence.presence import PresenceCoordinator
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import CLIENT_ID, client, snapshot


def store_with_metadata(hostname: str | None, ip_address: str | None) -> ObserverStore:
    """Create one available observer store with optional metadata."""
    raw = client("present")
    raw["hostname"] = hostname
    raw["ip_address"] = ip_address
    store = ObserverStore()
    store.apply_snapshot(
        parse_snapshot(snapshot(clients=[raw])),
        available=True,
    )
    return store


def test_global_metadata_selects_each_field_independently() -> None:
    """Hostname and IP can come from different newest observers."""
    first = store_with_metadata("tablet", None)
    second = store_with_metadata(None, "192.168.1.20")
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)

    result = select_client_metadata(coordinator, CLIENT_ID)

    assert result.hostname == "tablet"
    assert result.hostname_source == "ap1"
    assert result.ip_address == "192.168.1.20"
    assert result.ip_address_source == "ap2"


def test_empty_update_does_not_erase_last_non_empty_metadata() -> None:
    """An empty field from one snapshot cannot erase its prior valid value."""
    store = store_with_metadata("known-host", "192.168.1.20")
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", store)

    raw = client("present")
    raw["hostname"] = ""
    raw["ip_address"] = None
    store.update_client(parse_client(raw), 5)

    result = select_client_metadata(coordinator, CLIENT_ID)
    assert result.hostname == "known-host"
    assert result.ip_address == "192.168.1.20"


def test_preferred_observer_wins_when_it_has_non_empty_value() -> None:
    """An AP-specific view prefers its own available metadata."""
    first = store_with_metadata("global-newer", "192.168.1.10")
    second = store_with_metadata("local-host", None)
    now = datetime.now(UTC)
    first.metadata_observed_at[CLIENT_ID]["hostname"] = now + timedelta(seconds=1)
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)

    result = select_client_metadata(
        coordinator, CLIENT_ID, preferred_observer="ap2"
    )

    assert result.hostname == "local-host"
    assert result.hostname_source == "ap2"
    assert result.ip_address == "192.168.1.10"
    assert result.ip_address_source == "ap1"
