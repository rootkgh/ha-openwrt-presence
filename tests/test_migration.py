"""Tests for read-only migration inventory."""

import json
from datetime import UTC, datetime
from enum import Enum
from types import SimpleNamespace

from custom_components.openwrt_presence.migration import (
    build_migration_inventory,
    build_migration_journal_proposal,
    build_migration_preflight,
    build_secure_migration_backup_payload,
    persist_secure_migration_backup_payload,
    verify_secure_migration_backup,
)


class _Disabler(Enum):
    USER = "user"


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
    legacy_entity = _entity("device_tracker.client", "legacy", "device-a")
    existing_global = _entity("device_tracker.global_client", "parent", "device-a")
    existing_global.unique_id = "global_mac:02:00:00:00:00:01"
    report = build_migration_inventory(
        [_entry("legacy", "observer-a")],
        [_device("device-a", {"legacy"})],
        [legacy_entity, existing_global],
    )

    assert report["status"] == "blocked"
    assert "global_tracker_unique_id_collision" in report["blocked_reasons"]


def test_inventory_groups_same_client_across_observers_for_review():
    first = _entity("device_tracker.ap1_phone", "entry-a", "device-ap1")
    second = _entity("device_tracker.ap2_phone", "entry-b", "device-ap2")
    second.unique_id = "entry-b_mac:02:00:00:00:00:01"
    report = build_migration_inventory(
        [_entry("entry-a", "observer-a"), _entry("entry-b", "observer-b")],
        [
            _device("device-ap1", {"entry-a"}),
            _device("device-ap2", {"entry-b"}),
        ],
        [first, second],
    )

    assert report["status"] == "review_required"
    assert report["clients"] == [
        {
            "mac": "02:00:00:00:00:01",
            "entity_ids": [
                "device_tracker.ap1_phone",
                "device_tracker.ap2_phone",
            ],
            "source_device_ids": ["device-ap1", "device-ap2"],
            "source_entry_ids": ["entry-a", "entry-b"],
            "areas": [],
            "requires_device_metadata_review": True,
            "source_device_metadata": [
                {
                    "device_id": "device-ap1",
                    "name": "Client 02:00:00:00:00:01",
                    "name_by_user": None,
                    "area_id": None,
                    "disabled_by": None,
                    "manufacturer": None,
                    "model": None,
                    "sw_version": None,
                    "hw_version": None,
                    "labels": [],
                },
                {
                    "device_id": "device-ap2",
                    "name": "Client 02:00:00:00:00:01",
                    "name_by_user": None,
                    "area_id": None,
                    "disabled_by": None,
                    "manufacturer": None,
                    "model": None,
                    "sw_version": None,
                    "hw_version": None,
                    "labels": [],
                },
            ],
            "conflicting_device_metadata_fields": [],
            "entity_metadata": [
                {
                    "entity_id": "device_tracker.ap1_phone",
                    "name": None,
                    "original_name": None,
                    "icon": None,
                    "original_icon": None,
                    "disabled_by": None,
                    "area_id": None,
                    "labels": [],
                },
                {
                    "entity_id": "device_tracker.ap2_phone",
                    "name": None,
                    "original_name": None,
                    "icon": None,
                    "original_icon": None,
                    "disabled_by": None,
                    "area_id": None,
                    "labels": [],
                },
            ],
        }
    ]


def test_inventory_blocks_one_device_assigned_to_multiple_client_macs():
    first = _entity("device_tracker.phone", "entry-a", "device-a")
    second = _entity("device_tracker.tablet", "entry-a", "device-a")
    second.unique_id = "entry-a_mac:02:00:00:00:00:02"
    report = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [first, second],
    )

    assert report["status"] == "blocked"
    assert "device_shared_by_multiple_clients" in report["blocked_reasons"]


def test_inventory_captures_user_metadata_needed_for_preservation():
    entity = _entity("device_tracker.phone", "entry-a", "device-a")
    entity.name = "Family phone"
    entity.original_name = "Phone"
    entity.icon = "mdi:cellphone"
    entity.original_icon = None
    entity.labels = {"family", "mobile"}
    entity.area_id = "living-room"
    entity.disabled_by = _Disabler.USER

    device = _device("device-a", {"entry-a"})
    device.name_by_user = "My phone"
    device.disabled_by = SimpleNamespace(value="user")
    device.manufacturer = "Example"
    device.model = "Phone X"
    device.sw_version = "1.0"
    device.hw_version = "rev-a"
    device.serial_number = "serial-redacted-by-test"
    device.labels = {"personal"}

    report = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [device],
        [entity],
    )

    assert report["clients"][0]["entity_metadata"] == [
        {
            "entity_id": "device_tracker.phone",
            "name": "Family phone",
            "original_name": "Phone",
            "icon": "mdi:cellphone",
            "original_icon": None,
            "disabled_by": "user",
            "area_id": "living-room",
            "labels": ["family", "mobile"],
        }
    ]
    assert report["devices"][0]["name_by_user"] == "My phone"
    assert report["devices"][0]["disabled_by"] == "user"
    assert report["devices"][0]["manufacturer"] == "Example"
    assert report["devices"][0]["model"] == "Phone X"
    assert report["devices"][0]["labels"] == ["personal"]


def test_inventory_reports_conflicting_client_device_metadata():
    first = _device("device-ap1", {"entry-a"})
    first.name_by_user = "Living room phone"
    first.area_id = "living-room"
    first.manufacturer = "Vendor A"
    first.model = "Model A"
    first.labels = {"family"}

    second = _device("device-ap2", {"entry-b"})
    second.name_by_user = "Bedroom phone"
    second.area_id = "bedroom"
    second.manufacturer = "Vendor B"
    second.model = "Model B"
    second.labels = {"mobile"}

    first_entity = _entity("device_tracker.ap1_phone", "entry-a", "device-ap1")
    second_entity = _entity("device_tracker.ap2_phone", "entry-b", "device-ap2")
    second_entity.unique_id = "entry-b_mac:02:00:00:00:00:01"

    report = build_migration_inventory(
        [_entry("entry-a", "observer-a"), _entry("entry-b", "observer-b")],
        [first, second],
        [first_entity, second_entity],
    )

    client = report["clients"][0]
    assert client["requires_device_metadata_review"] is True
    assert client["conflicting_device_metadata_fields"] == [
        "name_by_user",
        "area_id",
        "manufacturer",
        "model",
        "labels",
    ]
    assert client["source_device_metadata"][0]["labels"] == ["family"]
    assert client["source_device_metadata"][1]["labels"] == ["mobile"]


def test_inventory_blocks_orphaned_integration_entities():
    orphan = _entity(
        "device_tracker.orphan",
        "deleted-entry",
        "device-orphan",
    )
    report = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [],
        [orphan],
    )

    assert report["status"] == "blocked"
    assert "missing_source_config_entry" in report["blocked_reasons"]
    assert report["orphaned_entities"] == [
        {
            "entity_id": "device_tracker.orphan",
            "unique_id": "deleted-entry_mac:02:00:00:00:00:01",
            "config_entry_id": "deleted-entry",
            "device_id": "device-orphan",
        }
    ]


def test_merge_plan_preserves_tracker_ids_and_moves_ownership_to_parent():
    first = _entity("device_tracker.ap1_phone", "entry-a", "device-ap1")
    second = _entity("device_tracker.ap2_phone", "entry-b", "device-ap2")
    second.unique_id = "entry-b_mac:02:00:00:00:00:01"

    report = build_migration_inventory(
        [_entry("entry-a", "observer-a"), _entry("entry-b", "observer-b")],
        [
            _device("device-ap1", {"entry-a"}),
            _device("device-ap2", {"entry-b"}),
        ],
        [first, second],
    )

    plan = report["merge_plan"][0]
    assert plan["client_mac"] == "02:00:00:00:00:01"
    assert plan["device_action"] == "merge_into_single_mac_device"
    assert plan["canonical_device"] == {
        "connection_type": "mac",
        "connection": "02:00:00:00:00:01",
        "name_default": "Client 02:00:00:00:00:01",
    }
    assert [
        (
            action["entity_id"],
            action["unique_id"],
            action["target_owner"],
            action["target_config_subentry_id"],
            action["preserve_entity_id"],
            action["preserve_unique_id"],
            action["preserve_registry_metadata"],
        )
        for action in plan["entity_actions"]
    ] == [
        (
            "device_tracker.ap1_phone",
            "entry-a_mac:02:00:00:00:00:01",
            "future_parent_entry",
            None,
            True,
            True,
            True,
        ),
        (
            "device_tracker.ap2_phone",
            "entry-b_mac:02:00:00:00:00:01",
            "future_parent_entry",
            None,
            True,
            True,
            True,
        ),
    ]
    assert report["mutation_performed"] is False


def test_inventory_snapshot_fingerprint_is_deterministic():
    args = (
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [_entity("device_tracker.phone", "entry-a", "device-a")],
    )

    first = build_migration_inventory(*args)
    second = build_migration_inventory(*args)

    assert first["snapshot_fingerprint"] == second["snapshot_fingerprint"]
    assert len(first["snapshot_fingerprint"]) == 64


def test_preflight_requires_reviewed_current_snapshot_and_lists_safeguards():
    inventory = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [_entity("device_tracker.phone", "entry-a", "device-a")],
    )

    preflight = build_migration_preflight(inventory, inventory["snapshot_fingerprint"])

    assert preflight["schema_version"] == 1
    assert preflight["mode"] == "preflight_only"
    assert preflight["ready_for_execution"] is True
    assert preflight["mutation_performed"] is False
    assert preflight["blocked_reasons"] == []
    assert "create_and_verify_full_registry_backup" in preflight["required_safeguards"]
    assert "rollback_from_journal_on_any_failure" in preflight["required_safeguards"]


def test_preflight_blocks_unreviewed_or_stale_snapshot():
    inventory = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [_entity("device_tracker.phone", "entry-a", "device-a")],
    )

    unreviewed = build_migration_preflight(inventory, "")
    stale = build_migration_preflight(inventory, "0" * 64)

    assert unreviewed["ready_for_execution"] is False
    assert stale["ready_for_execution"] is False
    assert "snapshot_changed_or_unreviewed" in stale["blocked_reasons"]
    assert stale["mutation_performed"] is False


def test_preflight_blocks_client_metadata_conflict():
    first = _device("device-ap1", {"entry-a"})
    first.name_by_user = "Living room phone"
    second = _device("device-ap2", {"entry-b"})
    second.name_by_user = "Bedroom phone"
    first_entity = _entity("device_tracker.ap1_phone", "entry-a", "device-ap1")
    second_entity = _entity("device_tracker.ap2_phone", "entry-b", "device-ap2")
    second_entity.unique_id = "entry-b_mac:02:00:00:00:00:01"
    inventory = build_migration_inventory(
        [_entry("entry-a", "observer-a"), _entry("entry-b", "observer-b")],
        [first, second],
        [first_entity, second_entity],
    )

    preflight = build_migration_preflight(inventory, inventory["snapshot_fingerprint"])

    assert preflight["ready_for_execution"] is False
    assert "client_merge_blocked" in preflight["blocked_reasons"]


def test_snapshot_fingerprint_changes_when_registry_ownership_or_metadata_changes():
    entity = _entity("device_tracker.phone", "entry-a", "device-a")
    device = _device("device-a", {"entry-a"})
    args = ([_entry("entry-a", "observer-a")], [device], [entity])

    before = build_migration_inventory(*args)["snapshot_fingerprint"]
    entity.area_id = "living-room"
    after_entity_change = build_migration_inventory(*args)["snapshot_fingerprint"]
    device.config_entries.add("entry-b")
    after_ownership_change = build_migration_inventory(*args)["snapshot_fingerprint"]

    assert before != after_entity_change
    assert after_entity_change != after_ownership_change


def test_journal_proposal_contains_before_image_but_is_not_persisted():
    entity = _entity("device_tracker.phone", "entry-a", "device-a")
    entity.name = "Family phone"
    entity.icon = "mdi:cellphone"
    entity.labels = {"family"}
    device = _device("device-a", {"entry-a"})
    device.identifiers = {("openwrt_presence", "client-01")}
    device.connections = {("mac", "02:00:00:00:00:01")}
    inventory = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [device],
        [entity],
    )

    journal = build_migration_journal_proposal(
        inventory, inventory["snapshot_fingerprint"], "test-migration-001"
    )

    assert journal["schema_version"] == 1
    assert journal["migration_id"] == "test-migration-001"
    assert journal["status"] == "prepared"
    assert journal["persisted"] is False
    assert journal["mutation_performed"] is False
    assert journal["before_image"]["entities"][0]["entity_id"] == "device_tracker.phone"
    assert journal["before_image"]["entities"][0]["name"] == "Family phone"
    assert journal["before_image"]["entities"][0]["icon"] == "mdi:cellphone"
    assert journal["before_image"]["entities"][0]["labels"] == ["family"]
    assert journal["before_image"]["devices"][0]["identifiers"] == [
        ["openwrt_presence", "client-01"]
    ]
    assert journal["before_image"]["devices"][0]["connections"] == [
        ["mac", "02:00:00:00:00:01"]
    ]
    assert journal["steps"][0]["status"] == "not_started"
    assert journal["rollback"]["required"] is True
    assert journal["rollback"]["verified"] is False
    assert journal["rollback"]["cleanup_allowed"] is False


def test_journal_proposal_stays_blocked_for_stale_snapshot():
    inventory = build_migration_inventory(
        [_entry("entry-a", "observer-a")],
        [_device("device-a", {"entry-a"})],
        [_entity("device_tracker.phone", "entry-a", "device-a")],
    )

    journal = build_migration_journal_proposal(
        inventory, "stale-fingerprint", "test-migration-stale"
    )

    assert journal["status"] == "blocked"
    assert journal["persisted"] is False
    assert journal["mutation_performed"] is False
    assert journal["steps"][0]["status"] == "not_started"


def test_preflight_blocks_when_there_are_no_legacy_entries():
    inventory = build_migration_inventory([], [], [])

    preflight = build_migration_preflight(inventory, inventory["snapshot_fingerprint"])

    assert preflight["ready_for_execution"] is False
    assert "no_legacy_entries_to_migrate" in preflight["blocked_reasons"]


def test_inventory_detects_conflicting_device_names():
    first = _device("device-ap1", {"entry-a"})
    second = _device("device-ap2", {"entry-b"})
    second.name = "Bedroom phone"
    first_entity = _entity("device_tracker.ap1_phone", "entry-a", "device-ap1")
    second_entity = _entity("device_tracker.ap2_phone", "entry-b", "device-ap2")
    second_entity.unique_id = "entry-b_mac:02:00:00:00:00:01"

    report = build_migration_inventory(
        [_entry("entry-a", "observer-a"), _entry("entry-b", "observer-b")],
        [first, second],
        [first_entity, second_entity],
    )

    assert "name" in report["clients"][0]["conflicting_device_metadata_fields"]
    assert report["merge_plan"][0]["status"] == "blocked"


def test_secure_backup_payload_captures_sensitive_config_and_registry_context():
    entry = _entry("entry-a", "observer-a")
    entry.options = {"refresh_interval": 30}
    device = _device("device-a", {"entry-a"})
    device.name_by_user = "Family phone"
    device.identifiers = {("openwrt_presence", "client-01")}
    device.connections = {("mac", "02:00:00:00:00:01")}
    device.labels = {"family"}
    entity = _entity("device_tracker.phone", "entry-a", "device-a")
    entity.name = "Family phone"
    entity.area_id = "living-room"
    entity.labels = {"mobile"}
    foreign = _entity(
        "sensor.foreign_context", "another-entry", "device-a", platform="other"
    )
    area = SimpleNamespace(
        id="living-room",
        name="Living room",
        picture=None,
        aliases={"lounge"},
        floor_id="ground",
        labels={"family"},
        created_at=datetime(2026, 12, 31, tzinfo=UTC),
        modified_at=datetime(2026, 12, 31, tzinfo=UTC),
    )
    label = SimpleNamespace(
        label_id="family",
        name="Family",
        description="Family devices",
        icon="mdi:account-group",
        color="blue",
    )

    payload = build_secure_migration_backup_payload(
        [entry],
        [device],
        [entity, foreign],
        [area],
        [
            label,
            SimpleNamespace(
                label_id="mobile",
                name="Mobile",
                description=None,
                icon=None,
                color=None,
            ),
        ],
        "backup-test-001",
    )

    assert payload["sensitive"] is True
    assert payload["credentials_may_be_present"] is True
    assert payload["complete"] is True
    assert payload["missing_device_ids"] == []
    assert payload["missing_area_ids"] == []
    assert payload["missing_label_ids"] == []
    assert payload["persisted"] is False
    assert payload["read_back_verified"] is False
    assert payload["mutation_performed"] is False
    assert payload["config_entries"][0]["data"]["token"] == "never-export-this"
    assert payload["config_entries"][0]["options"] == {"refresh_interval": 30}
    assert payload["devices"][0]["name_by_user"] == "Family phone"
    assert [item["entity_id"] for item in payload["entities"]] == [
        "device_tracker.phone",
        "sensor.foreign_context",
    ]
    assert payload["areas"][0]["id"] == "living-room"
    assert payload["areas"][0]["created_at"] == "2026-12-31T00:00:00+00:00"
    assert payload["labels"][0]["label_id"] == "family"
    assert "never-export-this" not in str(
        build_migration_inventory([entry], [device], [entity, foreign])
    )
    assert entry.data["token"] == "never-export-this"


def test_secure_backup_payload_rejects_unsupported_values():
    entry = _entry("entry-a", "observer-a")
    entry.options = {"unsupported": object()}
    try:
        build_secure_migration_backup_payload(
            [entry], [], [], [], [], "backup-invalid-001"
        )
    except TypeError as err:
        assert "Unsupported backup value type" in str(err)
    else:
        raise AssertionError("unsupported backup values must fail closed")


def test_secure_backup_payload_requires_migration_id():
    try:
        build_secure_migration_backup_payload([], [], [], [], [], " ")
    except ValueError as err:
        assert "migration_id must not be empty" in str(err)
    else:
        raise AssertionError("empty migration IDs must be rejected")


def test_secure_backup_payload_marks_unresolved_registry_references_incomplete():
    entity = _entity("device_tracker.phone", "entry-a", "missing-device")
    entity.area_id = "missing-area"
    entity.labels = {"missing-label"}

    payload = build_secure_migration_backup_payload(
        [_entry("entry-a", "observer-a")],
        [],
        [entity],
        [],
        [],
        "backup-incomplete-001",
    )

    assert payload["complete"] is False
    assert payload["missing_device_ids"] == ["missing-device"]
    assert payload["missing_area_ids"] == ["missing-area"]
    assert payload["missing_label_ids"] == ["missing-label"]
    assert payload["persisted"] is False
    assert payload["mutation_performed"] is False


def test_secure_backup_persists_atomically_with_restrictive_permissions(tmp_path):
    payload = {
        "migration_id": "migration_20261231",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"data": {"token": "secret-value"}}],
    }

    result = persist_secure_migration_backup_payload(payload, tmp_path)

    backup_dir = tmp_path / "openwrt_presence_backups"
    backup_file = backup_dir / "migration_20261231.json"
    assert result["persisted"] is True
    assert result["read_back_verified"] is True
    assert result["mutation_performed"] is False
    assert result["sha256"]
    assert backup_dir.stat().st_mode & 0o777 == 0o700
    assert backup_file.stat().st_mode & 0o777 == 0o600
    assert json.loads(backup_file.read_text()) == payload
    assert not list(backup_dir.glob(".pending-*"))


def test_secure_backup_rejects_incomplete_payload(tmp_path):
    payload = {
        "migration_id": "migration_1",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": False,
    }

    try:
        persist_secure_migration_backup_payload(payload, tmp_path)
    except ValueError as err:
        assert "complete" in str(err)
    else:
        raise AssertionError("Incomplete backup payload must be rejected")

    assert not (tmp_path / "openwrt_presence_backups").exists()


def test_secure_backup_rejects_unsafe_migration_id(tmp_path):
    payload = {
        "migration_id": "../outside",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
    }

    try:
        persist_secure_migration_backup_payload(payload, tmp_path)
    except ValueError as err:
        assert "migration_id" in str(err)
    else:
        raise AssertionError("Unsafe migration ID must be rejected")


def test_secure_backup_does_not_overwrite_existing_backup(tmp_path):
    payload = {
        "migration_id": "same_id",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"entry_id": "entry-a"}],
    }
    persist_secure_migration_backup_payload(payload, tmp_path)

    try:
        persist_secure_migration_backup_payload(payload, tmp_path)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Existing backup must never be overwritten")


def test_secure_backup_rejects_payload_without_config_entries(tmp_path):
    payload = {
        "migration_id": "migration_without_entries",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
    }

    try:
        persist_secure_migration_backup_payload(payload, tmp_path)
    except ValueError as err:
        assert "Config Entry" in str(err)
    else:
        raise AssertionError("Backup without Config Entries must be rejected")


def test_secure_backup_rejects_symlink_backup_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    backup_dir = tmp_path / "openwrt_presence_backups"
    backup_dir.symlink_to(outside, target_is_directory=True)
    payload = {
        "migration_id": "symlink_test",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"entry_id": "entry-a"}],
    }

    try:
        persist_secure_migration_backup_payload(payload, tmp_path)
    except OSError as err:
        assert "symbolic link" in str(err)
    else:
        raise AssertionError("Symbolic-link backup directory must be rejected")
    assert not list(outside.iterdir())


def test_secure_backup_verifier_checks_content_and_returns_metadata_only(tmp_path):
    payload = {
        "migration_id": "verify_me",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"data": {"token": "secret"}}],
    }
    stored = persist_secure_migration_backup_payload(payload, tmp_path)

    verified = verify_secure_migration_backup("verify_me", tmp_path, stored["sha256"])

    assert verified["read_back_verified"] is True
    assert verified["restore_applied"] is False
    assert "secret" not in str(verified)


def test_secure_backup_verifier_rejects_modified_content(tmp_path):
    payload = {
        "migration_id": "tampered",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"data": {"token": "secret"}}],
    }
    stored = persist_secure_migration_backup_payload(payload, tmp_path)
    backup_file = tmp_path / "openwrt_presence_backups" / "tampered.json"
    backup_file.write_text("{}")

    try:
        verify_secure_migration_backup("tampered", tmp_path, stored["sha256"])
    except OSError as err:
        assert "SHA-256" in str(err)
    else:
        raise AssertionError("Modified backup content must fail verification")


def test_secure_backup_verifier_rejects_wrong_permissions(tmp_path):
    payload = {
        "migration_id": "bad_mode",
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": True,
        "config_entries": [{"entry_id": "entry-a"}],
    }
    stored = persist_secure_migration_backup_payload(payload, tmp_path)
    backup_file = tmp_path / "openwrt_presence_backups" / "bad_mode.json"
    backup_file.chmod(0o644)

    try:
        verify_secure_migration_backup("bad_mode", tmp_path, stored["sha256"])
    except OSError as err:
        assert "permissions" in str(err)
    else:
        raise AssertionError("Unsafe backup permissions must be rejected")
