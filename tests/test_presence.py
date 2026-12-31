"""Tests for parent-level presence aggregation."""

from custom_components.openwrt_presence.models import parse_snapshot
from custom_components.openwrt_presence.presence import aggregate_presence
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import CLIENT_ID, snapshot


def make_store(state: str = "absent", *, available: bool = True) -> ObserverStore:
    """Create a source store with an authoritative test snapshot."""
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(snapshot(state)), available=available)
    return store


def test_present_wins_over_absent_and_unknown() -> None:
    """Any healthy observer reporting present makes the aggregate present."""
    stores = {
        "ap-a": make_store("present"),
        "ap-b": make_store("unknown"),
    }

    assert aggregate_presence(stores, CLIENT_ID).available
    assert aggregate_presence(stores, CLIENT_ID).is_connected is True


def test_unknown_is_preserved_when_all_observers_are_available() -> None:
    """Unknown is not converted into absence."""
    stores = {
        "ap-a": make_store("absent"),
        "ap-b": make_store("unknown"),
    }

    result = aggregate_presence(stores, CLIENT_ID)
    assert result.available
    assert result.is_connected is None


def test_absent_requires_every_observer_to_be_available() -> None:
    """An offline observer cannot be interpreted as a departure."""
    stores = {
        "ap-a": make_store("absent"),
        "ap-b": make_store("absent", available=False),
    }

    result = aggregate_presence(stores, CLIENT_ID)
    assert not result.available
    assert result.is_connected is None


def test_absent_when_all_authoritative_observers_are_absent() -> None:
    """Absence is emitted only after all observers are healthy."""
    stores = {"ap-a": make_store("absent"), "ap-b": make_store("absent")}

    result = aggregate_presence(stores, CLIENT_ID)
    assert result.available
    assert result.is_connected is False


def test_empty_observer_set_is_unavailable() -> None:
    """An empty parent entry cannot fabricate absence."""
    result = aggregate_presence({}, CLIENT_ID)
    assert not result.available
    assert result.is_connected is None



def test_unknown_from_healthy_observer_is_not_hidden_by_offline_peer() -> None:
    """A usable unknown observation takes precedence over peer unavailability."""
    stores = {
        "ap-a": make_store("unknown"),
        "ap-b": make_store("absent", available=False),
    }

    result = aggregate_presence(stores, CLIENT_ID)
    assert result.available
    assert result.is_connected is None
