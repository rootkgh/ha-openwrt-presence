"""Tests for multi-observer presence aggregation."""

from custom_components.openwrt_presence.models import parse_client, parse_snapshot
from custom_components.openwrt_presence.presence import PresenceCoordinator
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import CLIENT_ID, client, snapshot


def make_store(state: str = "present") -> ObserverStore:
    """Return an observer store with one authoritative client."""
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(snapshot(state)), available=True)
    return store


def test_presence_is_present_when_any_available_observer_sees_client() -> None:
    """One positive Wi-Fi observation is sufficient for global presence."""
    first = make_store("absent")
    second = make_store("present")
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)

    assert coordinator.state(CLIENT_ID) == "present"


def test_presence_is_absent_when_all_observers_are_authoritatively_absent() -> None:
    """All available sources must report no presence before returning absent."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store("absent"))
    coordinator.register("ap2", make_store("absent"))

    assert coordinator.state(CLIENT_ID) == "absent"


def test_unavailable_observer_prevents_false_absence() -> None:
    """An unavailable AP cannot be treated as an authoritative absence."""
    first = make_store("absent")
    second = make_store("absent")
    second.set_available(False)
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)

    assert coordinator.state(CLIENT_ID) == "unknown"

    first.update_client(parse_client(client("present")), 5)
    assert coordinator.state(CLIENT_ID) == "present"


def test_new_clients_and_updates_notify_aggregate_listeners() -> None:
    """Dynamic clients remain subscribed after their first discovery."""
    store = make_store()
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", store)
    changed: list[str] = []
    coordinator.subscribe(changed.append)

    second_id = "mac:02:00:00:00:00:02"
    store.update_client(parse_client(client("present", second_id)), 5)
    store.update_client(parse_client(client("absent", second_id)), 6)

    assert changed == [second_id, second_id]
    assert coordinator.state(second_id) == "absent"


def test_unregister_removes_only_that_observers_contribution() -> None:
    """Removing one AP leaves other observer state intact."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store("present"))
    coordinator.register("ap2", make_store("absent"))

    coordinator.unregister("ap1")

    assert coordinator.state(CLIENT_ID) == "absent"
