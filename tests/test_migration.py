"""Tests for read-only migration inventory."""

from types import SimpleNamespace

from custom_components.openwrt_presence.migration import build_migration_inventory


def _entry(entry_id: str, observer_id: str):
    return SimpleNamespace(
        domain="openwrt_presence",
        entry_id=entry_id,
        title=observer_id,
        data={"agent_id": observer_id, "token": "never-export-this"},
        subentries={},
    )


def _entity(
    entity_id: str,
    entry_id: str,
    device_id: str,
    platform: str = "openwrt_presence",
):
    return SimpleNamespace(
        entity_id=entity_id,
        unique_id=f"{entry_id}_mac:02:00:00:00:00:01",
        platform=platform,
        domain="device_tracker",
        config_entry_id=entry_id,
        config_subentry_id=None,
        device_id=device_id,
        disabled_by=None,
        area_id=None,
    )


def _device(device_id: str, config_entries: set[str]):
    return SimpleNamespace(
        id=device_id,
        name="Client 02:00:00:00:00:01",
        area_id=None,
        config_entries=config_entries,
        config_subentries={},
    )


def test_inventory_is_read_only_and_omits_credentials():
    report = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [_entity("device_tracker.client", "entry-a", "device-a")],
    )

    assert report["mode"] == "read_only"
    assert report["status"] == "review_required"
    assert report["mutation_performed"] is False
    assert "token" not in str(report)
    assert "never-export-this" not in str(report)
    assert report["entities"][0]["entity_id"] == "device_tracker.client"


def test_inventory_blocks_duplicate_observer_identity():
    report = build_migration_inventory(
        [_entry("entry-a", "same"), _entry("entry-b", "same")],
        [],
        [],
    )

    assert report["status"] == "blocked"
    assert "duplicate_observer_identity" in report["blocked_reasons"]


def test_inventory_blocks_devices_with_foreign_entities():
    report = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [
            _entity("device_tracker.client", "entry-a", "device-a"),
            _entity(
                "sensor.foreign",
                "another-entry",
                "device-a",
                platform="other_integration",
            ),
        ],
    )

    assert report["status"] == "blocked"
    assert "device_contains_foreign_integration_entities" in report["blocked_reasons"]
    assert report["devices"][0]["foreign_entity_ids"] == ["sensor.foreign"]



def test_inventory_blocks_existing_parent_entry_alongside_legacy_entries():
    parent = SimpleNamespace(
        domain="openwrt_presence",
        entry_id="parent",
        title="OpenWrt Presence",
        data={},
        subentries={"observer-1": object()},
    )
    report = build_migration_inventory(
        [_entry("legacy", "observer-a"), parent],
        [],
        [],
    )

    assert report["status"] == "blocked"
    assert "parent_entry_already_exists" in report["blocked_reasons"]


def test_inventory_blocks_global_tracker_unique_id_collision():
    legacy_entity = _entity(
        "device_tracker.client", "legacy", "device-a"
    )
    existing_global = _entity(
        "device_tracker.global_client", "parent", "device-a"
    )
    existing_global.unique_id = "global_mac:02:00:00:00:00:01"
    report = build_migration_inventory(
        [_entry("legacy", "observer-a")],
        [_device("device-a", {"legacy"})],
        [legacy_entity, existing_global],
    )

    assert report["status"] == "blocked"
    assert "global_tracker_unique_id_collision" in report["blocked_reasons"]
