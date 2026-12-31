"""Safe registry migration from per-observer entries to one parent entry.

The caller must unload legacy entries before invoking this helper and must not
remove those entries until the migration has completed successfully.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


def async_migrate_legacy_registries(
    hass: HomeAssistant,
    parent_entry: ConfigEntry,
    observer_subentry_ids: dict[str, str],
    legacy_entries: list[ConfigEntry],
) -> None:
    """Move legacy observer/client devices and entities under the parent entry.

    Entity IDs, unique IDs, user names, areas, labels, disabled/hidden state,
    and other entity-registry preferences are left untouched. Observer devices
    are assigned to their matching AP subentry. MAC client devices and their
    entities are assigned to the parent entry without a subentry.

    This function deliberately does not remove legacy config entries. The
    caller owns that final step and should do it only after verifying setup.
    """
    if not legacy_entries:
        return

    legacy_ids = {entry.entry_id for entry in legacy_entries}
    if parent_entry.entry_id in legacy_ids:
        raise ValueError("The parent entry cannot also be a legacy entry")

    for entry in legacy_entries:
        if entry.state.value == "loaded":
            raise RuntimeError(
                f"Legacy entry {entry.entry_id} must be unloaded before migration"
            )
        if not entry.unique_id or entry.unique_id not in observer_subentry_ids:
            raise ValueError(
                f"No observer subentry mapping for legacy entry {entry.entry_id}"
            )

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    # Index only devices owned by the legacy OpenWrt Presence entries.
    # Preserve the caller's order (normally oldest/primary observer first) so
    # ties in customization do not select a different canonical device merely
    # because set iteration order changed between runs.
    legacy_devices = [
        device
        for entry in legacy_entries
        for device in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        )
    ]
    observer_device_subentries: dict[str, str] = {}
    client_devices: dict[str, list[dr.DeviceEntry]] = defaultdict(list)

    for device in legacy_devices:
        for domain, identifier in device.identifiers:
            if domain == DOMAIN and identifier in observer_subentry_ids:
                observer_device_subentries[device.id] = observer_subentry_ids[
                    identifier
                ]
        for connection_type, connection_value in device.connections:
            if connection_type == CONNECTION_NETWORK_MAC:
                client_devices[connection_value.upper()].append(device)

    # Resolve one canonical client device per MAC before changing any registry
    # records. Prefer a device already owned by the parent entry.
    canonical_clients: dict[str, dr.DeviceEntry] = {}
    duplicate_client_devices: list[str] = []
    for mac, candidates in client_devices.items():
        canonical = device_registry.async_get_device_by_connection(
            (CONNECTION_NETWORK_MAC, mac), parent_entry.entry_id
        )
        if canonical is None:
            # Preserve the most user-customized legacy device as the canonical
            # record; its device ID and user metadata survive the move.
            canonical = max(
                candidates,
                key=lambda item: (
                    item.name_by_user is not None,
                    item.area_id is not None,
                    bool(item.labels),
                ),
            )
        canonical_clients[mac] = canonical
        duplicates = [device for device in candidates if device.id != canonical.id]
        duplicate_client_devices.extend(device.id for device in duplicates)

    # Verify every registered integration entity has a safe destination before
    # applying any changes. Unknown legacy entities are not silently orphaned.
    entity_moves: list[tuple[er.RegistryEntry, str | None, str | None]] = []
    device_by_id = {device.id: device for device in legacy_devices}
    for entry in legacy_entries:
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        ):
            if registry_entry.platform != DOMAIN:
                continue
            device_id = registry_entry.device_id
            if device_id in observer_device_subentries:
                entity_moves.append(
                    (
                        registry_entry,
                        device_id,
                        observer_device_subentries[device_id],
                    )
                )
                continue

            mac: str | None = None
            if device_id in device_by_id:
                for connection_type, connection_value in device_by_id[
                    device_id
                ].connections:
                    if connection_type == CONNECTION_NETWORK_MAC:
                        mac = connection_value.upper()
                        break
            if mac is None and registry_entry.unique_id.startswith("global_mac:"):
                mac = registry_entry.unique_id.removeprefix("global_mac:").upper()
            if mac is None and "_mac:" in registry_entry.unique_id:
                mac = registry_entry.unique_id.split("_mac:", 1)[1].upper()

            if mac is None or mac not in canonical_clients:
                raise RuntimeError(
                    "Cannot safely map legacy entity "
                    f"{registry_entry.entity_id} to an observer or MAC device"
                )
            entity_moves.append((registry_entry, canonical_clients[mac].id, None))

    # A duplicate client device may be shared with another integration.
    # Do not rewrite another integration's entity registry entry. Since the
    # duplicate cannot safely be removed while such entities still reference
    # it, abort before the first registry mutation and let the user resolve the
    # shared-device relationship explicitly.
    for duplicate_id in duplicate_client_devices:
        foreign_entities = [
            registry_entry
            for registry_entry in er.async_entries_for_device(
                entity_registry, duplicate_id, include_disabled_entities=True
            )
            if registry_entry.platform != DOMAIN
        ]
        if foreign_entities:
            entity_ids = ", ".join(
                registry_entry.entity_id for registry_entry in foreign_entities
            )
            raise RuntimeError(
                "Cannot merge duplicate client device "
                f"{duplicate_id}; it is also used by other integrations: "
                f"{entity_ids}"
            )

    # All destinations are now validated. Merge duplicate metadata only
    # after preflight so a mapping error cannot leave a partially changed registry.
    for mac, canonical in canonical_clients.items():
        duplicates = [
            device for device in client_devices[mac] if device.id != canonical.id
        ]
        if duplicates:
            device_registry.async_update_device(
                canonical.id,
                new_connections=set().union(
                    canonical.connections,
                    *(device.connections for device in duplicates),
                ),
                new_identifiers=set().union(
                    canonical.identifiers,
                    *(device.identifiers for device in duplicates),
                ),
                labels=set().union(
                    canonical.labels,
                    *(device.labels for device in duplicates),
                ),
            )

    # Move device ownership first; entity registry updates can then point at
    # devices owned by the same parent config entry.
    for device in legacy_devices:
        if device.id in observer_device_subentries:
            device_registry.async_update_device(
                device.id,
                new_config_entry_id=parent_entry.entry_id,
                new_config_subentry_id=observer_device_subentries[device.id],
            )

    for mac, canonical in canonical_clients.items():
        if canonical.config_entry_id != parent_entry.entry_id:
            device_registry.async_update_device(
                canonical.id,
                new_config_entry_id=parent_entry.entry_id,
                new_config_subentry_id=None,
            )

    # Duplicate devices remain owned by their legacy entries until all
    # entity references have been redirected. Moving them first would create
    # duplicate MAC connections inside the parent entry.

    for registry_entry, destination_device_id, subentry_id in entity_moves:
        entity_registry.async_update_entity(
            registry_entry.entity_id,
            config_entry_id=parent_entry.entry_id,
            config_subentry_id=subentry_id,
            device_id=destination_device_id,
        )

    # Remove only duplicate MAC devices, and only after every entity has been
    # reassigned to the canonical device.
    for device_id in duplicate_client_devices:
        device_registry.async_remove_device(device_id)
