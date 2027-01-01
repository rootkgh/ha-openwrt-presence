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


def test_global_platform_owner_receives_existing_and_new_clients() -> None:
    """The elected global platform gets existing and newly discovered MACs."""
    store = make_store()
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", store)
    received: list[str] = []

    coordinator.register_global_platform("entry-1", received.append, enabled=True)
    assert received == [CLIENT_ID]

    second_id = "mac:02:00:00:00:00:02"
    store.update_client(parse_client(client("present", second_id)), 5)
    assert received == [CLIENT_ID, second_id]


def test_global_platform_ownership_transfers_on_unload() -> None:
    """The next loaded config-entry platform takes over global entity creation."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store())
    first: list[str] = []
    second: list[str] = []
    coordinator.register_global_platform("entry-1", first.append, enabled=True)
    coordinator.register_global_platform("entry-2", second.append, enabled=True)

    coordinator.unregister_global_platform("entry-1")

    assert coordinator.global_enabled is True
    assert first == [CLIENT_ID]
    assert second == [CLIENT_ID]


def test_global_availability_requires_at_least_one_healthy_observer() -> None:
    """Global tracker availability follows the health of all configured APs."""
    coordinator = PresenceCoordinator()
    first = make_store("present")
    second = make_store("absent")
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)

    assert coordinator.available is True
    first.set_available(False)
    assert coordinator.available is True
    second.set_available(False)
    assert coordinator.available is False


def test_late_registry_restore_notifies_existing_global_owner() -> None:
    """A later AP can restore old MACs after another AP owns Global entities."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store())
    received: list[str] = []
    coordinator.register_global_platform("entry-1", received.append, enabled=False)

    old_id = "mac:02:00:00:00:00:03"
    coordinator.remember_client_ids({old_id})

    assert received == [CLIENT_ID, old_id]


def test_global_platform_restores_registry_only_client_ids() -> None:
    """Previously registered global MACs survive coordinator restarts."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store())
    old_id = "mac:02:00:00:00:00:03"
    coordinator.remember_client_ids({old_id})
    received: list[str] = []

    coordinator.register_global_platform("entry-1", received.append, enabled=True)

    assert received == [CLIENT_ID, old_id]


def test_unregister_notifies_known_clients_after_source_disappears() -> None:
    """Removing an unavailable observer refreshes every retained global MAC."""
    first = make_store("present")
    second = make_store("absent")
    first.set_available(False)
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", first)
    coordinator.register("ap2", second)
    changed: list[str] = []
    coordinator.subscribe(changed.append)

    coordinator.unregister("ap1")

    assert coordinator.state(CLIENT_ID) == "absent"
    assert changed == [CLIENT_ID]


def test_global_platform_is_registered_without_opt_in() -> None:
    """Global entities are registered even when new trackers default disabled."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store())
    coordinator.register("ap2", make_store("present"))
    disabled: list[str] = []
    enabled: list[str] = []

    coordinator.register_global_platform(
        "entry-disabled", disabled.append, enabled=False
    )
    assert disabled == [CLIENT_ID]

    coordinator.register_global_platform("entry-enabled", enabled.append, enabled=True)

    assert disabled == [CLIENT_ID]
    assert enabled == []
    assert coordinator.global_enabled is True


def test_global_opt_in_resets_after_all_platforms_unload() -> None:
    """A later fresh setup must opt in again after every platform is removed."""
    coordinator = PresenceCoordinator()
    coordinator.register("ap1", make_store())
    received: list[str] = []
    coordinator.register_global_platform("entry-1", received.append, enabled=True)

    coordinator.unregister_global_platform("entry-1")

    assert coordinator.global_enabled is False
