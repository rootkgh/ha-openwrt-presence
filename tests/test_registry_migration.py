"""Tests for safe migration of legacy per-observer registries."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.openwrt_presence.const import DOMAIN
from custom_components.openwrt_presence.registry_migration import (
    async_migrate_legacy_registries,
)

AGENT_A = "a" * 32
AGENT_B = "b" * 32
MAC = "AA:BB:CC:DD:EE:FF"


def _device(device_id, *, identifier=None, mac=None, config_entry_id="legacy-a"):
    identifiers = {(DOMAIN, identifier)} if identifier else set()
    connections = {("mac", mac)} if mac else set()
    return SimpleNamespace(
        id=device_id,
        identifiers=identifiers,
        connections=connections,
        config_entry_id=config_entry_id,
        labels=set(),
        name_by_user=None,
        area_id=None,
    )


def _entity(entity_id, unique_id, device_id, config_entry_id):
    return SimpleNamespace(
        entity_id=entity_id,
        unique_id=unique_id,
        device_id=device_id,
        platform=DOMAIN,
        config_entry_id=config_entry_id,
    )


def test_migration_moves_observers_and_merges_same_mac_clients(hass):
    """Observer devices become AP subentry devices; clients become parent devices."""
    observer_a = _device("observer-a", identifier=AGENT_A)
    observer_b = _device("observer-b", identifier=AGENT_B, config_entry_id="legacy-b")
    client_a = _device("client-a", mac=MAC)
    client_b = _device("client-b", mac=MAC, config_entry_id="legacy-b")
    devices = [observer_a, observer_b, client_a, client_b]

    entries = [
        _entity(
            "sensor.observer_a_status",
            f"{AGENT_A}_observer_status",
            "observer-a",
            "legacy-a",
        ),
        _entity(
            "sensor.observer_b_status",
            f"{AGENT_B}_observer_status",
            "observer-b",
            "legacy-b",
        ),
        _entity(
            "device_tracker.client_ap_a",
            f"{AGENT_A}_mac:{MAC}",
            "client-a",
            "legacy-a",
        ),
        _entity(
            "device_tracker.client_ap_b",
            f"{AGENT_B}_mac:{MAC}",
            "client-b",
            "legacy-b",
        ),
        _entity(
            "device_tracker.client_global",
            f"global_mac:{MAC}",
            "client-a",
            "legacy-a",
        ),
    ]
    device_registry = MagicMock()
    device_registry.async_get_device_by_connection.return_value = None
    entity_registry = MagicMock()
    legacy_a = SimpleNamespace(
        entry_id="legacy-a",
        unique_id=AGENT_A,
        state=SimpleNamespace(value="not_loaded"),
    )
    legacy_b = SimpleNamespace(
        entry_id="legacy-b",
        unique_id=AGENT_B,
        state=SimpleNamespace(value="not_loaded"),
    )
    parent = SimpleNamespace(entry_id="parent")

    with (
        patch(
            "custom_components.openwrt_presence.registry_migration.dr.async_get",
            return_value=device_registry,
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_get",
            return_value=entity_registry,
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.dr.async_entries_for_config_entry",
            side_effect=lambda registry, entry_id: [
                device for device in devices if device.config_entry_id == entry_id
            ],
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_entries_for_config_entry",
            side_effect=lambda registry, entry_id: [
                entity for entity in entries if entity.config_entry_id == entry_id
            ],
        ),
    ):
        async_migrate_legacy_registries(
            hass,
            parent,
            {AGENT_A: "subentry-a", AGENT_B: "subentry-b"},
            [legacy_a, legacy_b],
        )

    device_registry.async_update_device.assert_any_call(
        "observer-a",
        new_config_entry_id="parent",
        new_config_subentry_id="subentry-a",
    )
    device_registry.async_update_device.assert_any_call(
        "observer-b",
        new_config_entry_id="parent",
        new_config_subentry_id="subentry-b",
    )
    device_registry.async_update_device.assert_any_call(
        "client-a",
        new_config_entry_id="parent",
        new_config_subentry_id=None,
    )
    assert entity_registry.async_update_entity.call_count == len(entries)
    device_registry.async_remove_device.assert_called_once_with("client-b")


def test_migration_rejects_loaded_legacy_entry_before_registry_changes(hass):
    """Never mutate registries while a legacy observer is still loaded."""
    device_registry = MagicMock()
    entity_registry = MagicMock()
    loaded = SimpleNamespace(
        entry_id="legacy-a",
        unique_id=AGENT_A,
        state=SimpleNamespace(value="loaded"),
    )
    parent = SimpleNamespace(entry_id="parent")

    with (
        patch(
            "custom_components.openwrt_presence.registry_migration.dr.async_get",
            return_value=device_registry,
        ) as get_devices,
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_get",
            return_value=entity_registry,
        ) as get_entities,
        pytest.raises(RuntimeError, match="must be unloaded"),
    ):
        async_migrate_legacy_registries(hass, parent, {AGENT_A: "subentry-a"}, [loaded])

    get_devices.assert_not_called()
    get_entities.assert_not_called()


def test_migration_aborts_if_duplicate_client_has_foreign_entities(hass):
    """Never rewrite entities owned by another integration."""
    observer = _device("observer-a", identifier=AGENT_A)
    client_a = _device("client-a", mac=MAC)
    client_b = _device("client-b", mac=MAC, config_entry_id="legacy-b")
    devices = [observer, client_a, client_b]
    own_entity = _entity(
        "device_tracker.client_ap_b",
        f"{AGENT_B}_mac:{MAC}",
        "client-b",
        "legacy-b",
    )
    foreign_entity = SimpleNamespace(
        entity_id="sensor.other_integration",
        unique_id="foreign-1",
        device_id="client-b",
        platform="other_integration",
        config_entry_id="other-entry",
    )
    legacy_a = SimpleNamespace(
        entry_id="legacy-a",
        unique_id=AGENT_A,
        state=SimpleNamespace(value="not_loaded"),
    )
    legacy_b = SimpleNamespace(
        entry_id="legacy-b",
        unique_id=AGENT_B,
        state=SimpleNamespace(value="not_loaded"),
    )
    device_registry = MagicMock()
    device_registry.async_get_device_by_connection.return_value = None
    entity_registry = MagicMock()
    entity_registry.async_entries_for_device.return_value = [own_entity, foreign_entity]

    with (
        patch(
            "custom_components.openwrt_presence.registry_migration.dr.async_get",
            return_value=device_registry,
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_get",
            return_value=entity_registry,
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.dr.async_entries_for_config_entry",
            side_effect=lambda registry, entry_id: [
                device for device in devices if device.config_entry_id == entry_id
            ],
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_entries_for_config_entry",
            side_effect=lambda registry, entry_id: (
                [own_entity] if entry_id == "legacy-b" else []
            ),
        ),
        patch(
            "custom_components.openwrt_presence.registry_migration.er.async_entries_for_device",
            return_value=[own_entity, foreign_entity],
        ),
        pytest.raises(RuntimeError, match="other integrations"),
    ):
        async_migrate_legacy_registries(
            hass,
            SimpleNamespace(entry_id="parent"),
            {AGENT_A: "subentry-a", AGENT_B: "subentry-b"},
            [legacy_a, legacy_b],
        )

    device_registry.async_update_device.assert_not_called()
    device_registry.async_remove_device.assert_not_called()
    entity_registry.async_update_entity.assert_not_called()
