"""Read-only inventory for a future legacy-entry migration."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, cast

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import CONF_AGENT_ID, DOMAIN


def _backup_json_default(value: Any) -> Any:
    """Convert Home Assistant registry containers into JSON-safe backup values."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"Unsupported backup value type: {type(value).__name__}")


def _backup_json_copy(value: Any) -> Any:
    """Return a detached JSON-compatible copy or fail closed."""
    return json.loads(json.dumps(value, default=_backup_json_default))


def persist_secure_migration_backup_payload(
    payload: dict[str, Any], config_dir: str | Path
) -> dict[str, Any]:
    """Persist a complete sensitive backup atomically with restrictive access.

    This helper returns metadata only. It never returns, logs, or exposes the
    credential-bearing payload. A successful return means the file was
    fsynced, read back, hash-checked, and parsed back to the same JSON value.
    """
    migration_id = payload.get("migration_id")
    if not isinstance(migration_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,80}", migration_id
    ):
        raise ValueError("migration_id contains unsupported characters")
    if payload.get("sensitive") is not True or payload.get("complete") is not True:
        raise ValueError("Only complete sensitive backup payloads may be persisted")
    if payload.get("credentials_may_be_present") is not True:
        raise ValueError("Backup sensitivity marker is required")
    if not payload.get("config_entries"):
        raise ValueError("Backup must include at least one Config Entry")

    config_path = Path(config_dir)
    backup_dir = config_path / "openwrt_presence_backups"
    if backup_dir.is_symlink():
        raise OSError("Backup directory must not be a symbolic link")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if backup_dir.is_symlink() or not backup_dir.is_dir():
        raise OSError("Backup directory is not a safe directory")
    os.chmod(backup_dir, 0o700)

    target = backup_dir / f"{migration_id}.json"
    encoded = json.dumps(
        payload,
        default=_backup_json_default,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    expected_hash = hashlib.sha256(encoded).hexdigest()
    fd, temporary_name = tempfile.mkstemp(prefix=".pending-", dir=backup_dir)
    temporary = Path(temporary_name)
    committed = False
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())

        # A hard link commits the fully written temporary file atomically and
        # refuses to overwrite an earlier backup with the same migration ID.
        os.link(temporary, target, follow_symlinks=False)
        committed = True
        temporary.unlink()
        directory_fd = os.open(backup_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        read_back = target.read_bytes()
        actual_hash = hashlib.sha256(read_back).hexdigest()
        if actual_hash != expected_hash:
            raise OSError("Backup read-back hash mismatch")
        restored = json.loads(read_back)
        if restored != payload:
            raise OSError("Backup read-back content mismatch")
        if target.is_symlink() or (target.stat().st_mode & 0o777) != 0o600:
            raise OSError("Backup file permissions or type are unsafe")
        return {
            "migration_id": migration_id,
            "path": str(target),
            "sha256": actual_hash,
            "size_bytes": len(read_back),
            "persisted": True,
            "read_back_verified": True,
            "mutation_performed": False,
        }
    except Exception:
        if committed:
            target.unlink(missing_ok=True)
        raise
    finally:
        temporary.unlink(missing_ok=True)


def verify_secure_migration_backup(
    migration_id: str, config_dir: str | Path, expected_sha256: str
) -> dict[str, Any]:
    """Verify a persisted backup without returning or applying its contents."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", migration_id):
        raise ValueError("migration_id contains unsupported characters")
    if not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("expected_sha256 must be a SHA-256 hex digest")
    backup_dir = Path(config_dir) / "openwrt_presence_backups"
    if backup_dir.is_symlink() or not backup_dir.is_dir():
        raise OSError("Backup directory is missing or unsafe")
    if (backup_dir.stat().st_mode & 0o777) != 0o700:
        raise OSError("Backup directory permissions are unsafe")
    target = backup_dir / f"{migration_id}.json"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode) or (file_stat.st_mode & 0o777) != 0o600:
            raise OSError("Backup file type or permissions are unsafe")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            content = stream.read()
    finally:
        if fd >= 0:
            os.close(fd)
    actual_hash = hashlib.sha256(content).hexdigest()
    if actual_hash != expected_sha256:
        raise OSError("Backup SHA-256 verification failed")
    payload = json.loads(content)
    if (
        payload.get("migration_id") != migration_id
        or payload.get("sensitive") is not True
        or payload.get("complete") is not True
        or not payload.get("config_entries")
    ):
        raise ValueError("Backup payload metadata is incomplete or inconsistent")
    return {
        "migration_id": migration_id,
        "sha256": actual_hash,
        "size_bytes": len(content),
        "persisted": True,
        "read_back_verified": True,
        "restore_applied": False,
    }


def build_secure_migration_backup_payload(
    entries: list[Any],
    devices: list[Any],
    entities: list[Any],
    areas: list[Any],
    labels: list[Any],
    migration_id: str,
) -> dict[str, Any]:
    """Build a sensitive in-memory before-image; never persist or expose it.

    This payload deliberately includes Config Entry data/options, which may
    contain credentials. Callers must keep it local, never log or return it,
    and must not mutate registries until a separate durable-write/read-back
    verification step has succeeded.
    """
    if not migration_id.strip():
        raise ValueError("migration_id must not be empty")

    integration_entries = sorted(
        (entry for entry in entries if entry.domain == DOMAIN),
        key=lambda entry: entry.entry_id,
    )
    source_entry_ids = {entry.entry_id for entry in integration_entries}
    source_entities = [
        entity for entity in entities if entity.config_entry_id in source_entry_ids
    ]
    source_device_ids = {
        entity.device_id for entity in source_entities if entity.device_id is not None
    }
    source_devices = sorted(
        (device for device in devices if device.id in source_device_ids),
        key=lambda device: device.id,
    )
    source_device_ids = {device.id for device in source_devices}
    related_entities = sorted(
        (
            entity
            for entity in entities
            if entity.config_entry_id in source_entry_ids
            or entity.device_id in source_device_ids
        ),
        key=lambda entity: entity.entity_id,
    )

    referenced_area_ids = {
        area_id
        for area_id in (
            [getattr(entity, "area_id", None) for entity in related_entities]
            + [getattr(device, "area_id", None) for device in source_devices]
        )
        if area_id is not None
    }
    referenced_area_records = [
        area for area in areas if getattr(area, "id", None) in referenced_area_ids
    ]
    referenced_label_ids = {
        label_id
        for record in related_entities + source_devices + referenced_area_records
        for label_id in getattr(record, "labels", set())
    }
    available_area_ids = {getattr(area, "id", None) for area in areas}
    available_label_ids = {
        getattr(label, "label_id", getattr(label, "id", None)) for label in labels
    }
    missing_device_ids = sorted(
        {entity.device_id for entity in source_entities if entity.device_id is not None}
        - source_device_ids
    )
    missing_area_ids = sorted(referenced_area_ids - available_area_ids)
    missing_label_ids = sorted(referenced_label_ids - available_label_ids)

    payload = {
        "schema_version": 1,
        "migration_id": migration_id,
        "sensitive": True,
        "credentials_may_be_present": True,
        "complete": bool(integration_entries)
        and not (missing_device_ids or missing_area_ids or missing_label_ids),
        "missing_device_ids": missing_device_ids,
        "missing_area_ids": missing_area_ids,
        "missing_label_ids": missing_label_ids,
        "persisted": False,
        "read_back_verified": False,
        "mutation_performed": False,
        "config_entries": [
            {
                "entry_id": entry.entry_id,
                "domain": entry.domain,
                "title": entry.title,
                "unique_id": getattr(entry, "unique_id", None),
                "source": getattr(entry, "source", None),
                "version": getattr(entry, "version", None),
                "minor_version": getattr(entry, "minor_version", None),
                "data": _backup_json_copy(entry.data),
                "options": _backup_json_copy(getattr(entry, "options", {})),
                "disabled_by": (
                    entry.disabled_by.value
                    if getattr(entry, "disabled_by", None) is not None
                    else None
                ),
                "pref_disable_new_entities": getattr(
                    entry, "pref_disable_new_entities", False
                ),
                "pref_disable_polling": getattr(entry, "pref_disable_polling", False),
            }
            for entry in integration_entries
        ],
        "devices": [
            {
                field: _backup_json_copy(getattr(device, field, None))
                for field in (
                    "id",
                    "config_entries",
                    "config_subentries",
                    "identifiers",
                    "connections",
                    "name",
                    "name_by_user",
                    "area_id",
                    "disabled_by",
                    "manufacturer",
                    "model",
                    "sw_version",
                    "hw_version",
                    "serial_number",
                    "via_device_id",
                    "entry_type",
                    "configuration_url",
                    "primary_config_entry",
                    "labels",
                    "created_at",
                    "modified_at",
                )
            }
            for device in source_devices
        ],
        "entities": [
            {
                field: _backup_json_copy(getattr(entity, field, None))
                for field in (
                    "entity_id",
                    "unique_id",
                    "platform",
                    "domain",
                    "config_entry_id",
                    "config_subentry_id",
                    "device_id",
                    "disabled_by",
                    "area_id",
                    "name",
                    "original_name",
                    "icon",
                    "original_icon",
                    "entity_category",
                    "has_entity_name",
                    "translation_key",
                    "labels",
                    "options",
                    "categories",
                    "created_at",
                    "modified_at",
                )
            }
            for entity in related_entities
        ],
        "areas": [
            {
                field: _backup_json_copy(getattr(area, field, None))
                for field in (
                    "id",
                    "name",
                    "picture",
                    "aliases",
                    "floor_id",
                    "labels",
                    "icon",
                    "created_at",
                    "modified_at",
                )
            }
            for area in sorted(areas, key=lambda item: getattr(item, "id", ""))
            if getattr(area, "id", None) in referenced_area_ids
        ],
        "labels": [
            {
                field: _backup_json_copy(getattr(label, field, None))
                for field in ("label_id", "name", "description", "icon", "color")
            }
            for label in sorted(
                labels,
                key=lambda item: getattr(item, "label_id", getattr(item, "id", "")),
            )
            if getattr(label, "label_id", getattr(label, "id", None))
            in referenced_label_ids
        ],
    }
    # Validate the entire object now, before any caller can treat it as a
    # complete backup candidate. This still does not make it durable.
    return cast(dict[str, Any], _backup_json_copy(payload))


def _registry_comparison_value(value: Any) -> Any:
    """Normalize registry enum wrappers before comparing metadata values."""
    return getattr(value, "value", value)


def build_migration_inventory(
    entries: list[Any], devices: list[Any], entities: list[Any]
) -> dict[str, Any]:
    """Build a credential-free inventory; never mutate Home Assistant registries."""
    integration_entries = [entry for entry in entries if entry.domain == DOMAIN]
    legacy_entries = [
        entry for entry in integration_entries if not getattr(entry, "subentries", {})
    ]

    observer_ids = [
        entry.data.get(CONF_AGENT_ID)
        for entry in legacy_entries
        if entry.data.get(CONF_AGENT_ID)
    ]
    duplicate_observers = sorted(
        observer_id for observer_id, count in Counter(observer_ids).items() if count > 1
    )
    blocked_reasons: list[str] = []
    source_entry_ids = {entry.entry_id for entry in legacy_entries}
    known_entry_ids = {entry.entry_id for entry in integration_entries}
    orphaned_entities = [
        item
        for item in entities
        if item.platform == DOMAIN and item.config_entry_id not in known_entry_ids
    ]
    source_entities = [
        item for item in entities if item.config_entry_id in source_entry_ids
    ]
    if orphaned_entities:
        blocked_reasons.append("missing_source_config_entry")
    source_device_ids = {
        item.device_id for item in source_entities if item.device_id is not None
    }
    device_by_id = {item.id: item for item in devices}

    if duplicate_observers:
        blocked_reasons.append("duplicate_observer_identity")
    if legacy_entries and len(integration_entries) != len(legacy_entries):
        blocked_reasons.append("parent_entry_already_exists")

    source_entity_keys = {(item.platform, item.unique_id) for item in source_entities}
    target_global_ids = {
        f"global_mac:{item.unique_id.split('_mac:', 1)[1]}"
        for item in source_entities
        if "_mac:" in item.unique_id
    }
    if any(
        item.platform == DOMAIN
        and item.unique_id in target_global_ids
        and (item.platform, item.unique_id) not in source_entity_keys
        for item in entities
    ):
        blocked_reasons.append("global_tracker_unique_id_collision")

    # Group legacy trackers by their MAC suffix. The same client is expected
    # to have one legacy device per observer, but those devices may carry
    # conflicting user metadata that must be reviewed before consolidation.
    client_entities: dict[str, list[Any]] = {}
    device_macs: dict[str, set[str]] = {}
    for item in source_entities:
        if item.domain != "device_tracker" or "_mac:" not in item.unique_id:
            continue
        mac = item.unique_id.split("_mac:", 1)[1].upper()
        client_entities.setdefault(mac, []).append(item)
        if item.device_id is not None:
            device_macs.setdefault(item.device_id, set()).add(mac)

    if any(len(macs) > 1 for macs in device_macs.values()):
        blocked_reasons.append("device_shared_by_multiple_clients")

    client_inventory: list[dict[str, Any]] = [
        {
            "mac": mac,
            "entity_ids": sorted(item.entity_id for item in grouped),
            "source_device_ids": sorted(
                {item.device_id for item in grouped if item.device_id is not None}
            ),
            "source_entry_ids": sorted({item.config_entry_id for item in grouped}),
            "areas": sorted(
                {item.area_id for item in grouped if item.area_id is not None}
            ),
            "requires_device_metadata_review": (
                len({item.device_id for item in grouped if item.device_id is not None})
                > 1
            ),
            "source_device_metadata": [
                {
                    "device_id": device_id,
                    "name": device_by_id[device_id].name,
                    "name_by_user": getattr(
                        device_by_id[device_id], "name_by_user", None
                    ),
                    "area_id": device_by_id[device_id].area_id,
                    "disabled_by": (
                        device_by_id[device_id].disabled_by.value
                        if getattr(device_by_id[device_id], "disabled_by", None)
                        is not None
                        else None
                    ),
                    "manufacturer": getattr(
                        device_by_id[device_id], "manufacturer", None
                    ),
                    "model": getattr(device_by_id[device_id], "model", None),
                    "sw_version": getattr(device_by_id[device_id], "sw_version", None),
                    "hw_version": getattr(device_by_id[device_id], "hw_version", None),
                    "labels": sorted(getattr(device_by_id[device_id], "labels", set())),
                }
                for device_id in sorted(
                    {item.device_id for item in grouped if item.device_id is not None}
                )
                if device_id in device_by_id
            ],
            "conflicting_device_metadata_fields": [
                field
                for field in (
                    "name",
                    "name_by_user",
                    "area_id",
                    "disabled_by",
                    "manufacturer",
                    "model",
                    "sw_version",
                    "hw_version",
                )
                if len(
                    {
                        _registry_comparison_value(
                            getattr(device_by_id[device_id], field, None)
                        )
                        for device_id in {
                            item.device_id
                            for item in grouped
                            if item.device_id is not None
                        }
                        if device_id in device_by_id
                    }
                    - {None}
                )
                > 1
            ]
            + (
                ["labels"]
                if len(
                    {
                        tuple(sorted(getattr(device_by_id[device_id], "labels", set())))
                        for device_id in {
                            item.device_id
                            for item in grouped
                            if item.device_id is not None
                        }
                        if device_id in device_by_id
                    }
                )
                > 1
                else []
            ),
            "entity_metadata": [
                {
                    "entity_id": item.entity_id,
                    "name": getattr(item, "name", None),
                    "original_name": getattr(item, "original_name", None),
                    "icon": getattr(item, "icon", None),
                    "original_icon": getattr(item, "original_icon", None),
                    "disabled_by": (
                        item.disabled_by.value if item.disabled_by is not None else None
                    ),
                    "area_id": item.area_id,
                    "labels": sorted(getattr(item, "labels", set())),
                }
                for item in sorted(grouped, key=lambda item: item.entity_id)
            ],
        }
        for mac, grouped in sorted(client_entities.items())
    ]

    # Build a deterministic, read-only proposal for a future parent entry.
    # This plan is descriptive only and never mutates Home Assistant registries.
    merge_plan: list[dict[str, Any]] = []
    for client in client_inventory:
        mac = client["mac"]
        source_ids = client["source_device_ids"]
        client_blockers = []
        if client["conflicting_device_metadata_fields"]:
            client_blockers.append("conflicting_device_metadata")
        if any(device_id not in device_by_id for device_id in source_ids):
            client_blockers.append("missing_device_registry_record")
        merge_plan.append(
            {
                "client_mac": mac,
                "status": "review_required" if not client_blockers else "blocked",
                "canonical_device": {
                    "connection_type": "mac",
                    "connection": mac,
                    "name_default": f"Client {mac}",
                },
                "source_device_ids": source_ids,
                "device_action": (
                    "merge_into_single_mac_device"
                    if len(source_ids) > 1
                    else "retain_existing_mac_device"
                ),
                "entity_actions": [
                    {
                        "entity_id": item.entity_id,
                        "unique_id": item.unique_id,
                        "source_entry_id": item.config_entry_id,
                        "target_owner": "future_parent_entry",
                        "target_config_subentry_id": None,
                        "preserve_entity_id": True,
                        "preserve_unique_id": True,
                        "preserve_registry_metadata": True,
                        "attach_to_canonical_device": True,
                    }
                    for item in sorted(
                        client_entities.get(mac, []),
                        key=lambda item: item.entity_id,
                    )
                ],
                "metadata_conflicts": client["conflicting_device_metadata_fields"],
                "blocked_reasons": client_blockers,
            }
        )

    snapshot_payload = {
        "entries": [
            {
                "entry_id": entry.entry_id,
                "observer_id": entry.data.get(CONF_AGENT_ID),
            }
            for entry in sorted(legacy_entries, key=lambda entry: entry.entry_id)
        ],
        "entities": [
            {
                "entity_id": item.entity_id,
                "unique_id": item.unique_id,
                "platform": item.platform,
                "domain": item.domain,
                "config_entry_id": item.config_entry_id,
                "config_subentry_id": getattr(item, "config_subentry_id", None),
                "device_id": item.device_id,
                "area_id": item.area_id,
                "name": getattr(item, "name", None),
                "original_name": getattr(item, "original_name", None),
                "icon": getattr(item, "icon", None),
                "original_icon": getattr(item, "original_icon", None),
                "labels": sorted(getattr(item, "labels", set())),
                "disabled_by": (
                    item.disabled_by.value if item.disabled_by is not None else None
                ),
            }
            for item in sorted(source_entities, key=lambda item: item.entity_id)
        ],
        "devices": [
            {
                "device_id": device_id,
                "name": device_by_id[device_id].name,
                "name_by_user": getattr(device_by_id[device_id], "name_by_user", None),
                "area_id": device_by_id[device_id].area_id,
                "config_entry_ids": sorted(device_by_id[device_id].config_entries),
                "config_subentry_ids": sorted(
                    getattr(device_by_id[device_id], "config_subentries", {}).keys()
                ),
                "identifiers": sorted(
                    [
                        list(value)
                        for value in getattr(
                            device_by_id[device_id], "identifiers", set()
                        )
                    ]
                ),
                "connections": sorted(
                    [
                        list(value)
                        for value in getattr(
                            device_by_id[device_id], "connections", set()
                        )
                    ]
                ),
                "disabled_by": (
                    device_by_id[device_id].disabled_by.value
                    if getattr(device_by_id[device_id], "disabled_by", None) is not None
                    else None
                ),
                "manufacturer": getattr(device_by_id[device_id], "manufacturer", None),
                "model": getattr(device_by_id[device_id], "model", None),
                "sw_version": getattr(device_by_id[device_id], "sw_version", None),
                "hw_version": getattr(device_by_id[device_id], "hw_version", None),
                "labels": sorted(getattr(device_by_id[device_id], "labels", set())),
                "entity_ids": sorted(
                    item.entity_id for item in entities if item.device_id == device_id
                ),
            }
            for device_id in sorted(source_device_ids & device_by_id.keys())
        ],
    }
    snapshot_fingerprint = hashlib.sha256(
        json.dumps(snapshot_payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    missing_devices = sorted(source_device_ids - device_by_id.keys())
    if missing_devices:
        blocked_reasons.append("missing_device_registry_record")

    device_inventory: list[dict[str, Any]] = []
    for device_id in sorted(source_device_ids & device_by_id.keys()):
        device = device_by_id[device_id]
        device_entities = [item for item in entities if item.device_id == device_id]
        foreign_entities = [item for item in device_entities if item.platform != DOMAIN]
        if foreign_entities:
            blocked_reasons.append("device_contains_foreign_integration_entities")
        device_inventory.append(
            {
                "device_id": device_id,
                "name": device.name,
                "name_by_user": getattr(device, "name_by_user", None),
                "area_id": device.area_id,
                "disabled_by": (
                    device.disabled_by.value
                    if getattr(device, "disabled_by", None) is not None
                    else None
                ),
                "manufacturer": getattr(device, "manufacturer", None),
                "model": getattr(device, "model", None),
                "sw_version": getattr(device, "sw_version", None),
                "hw_version": getattr(device, "hw_version", None),
                "labels": sorted(getattr(device, "labels", set())),
                "identifiers": sorted(
                    [list(value) for value in getattr(device, "identifiers", set())]
                ),
                "connections": sorted(
                    [list(value) for value in getattr(device, "connections", set())]
                ),
                "config_entry_ids": sorted(device.config_entries),
                "config_subentry_ids": sorted(
                    getattr(device, "config_subentries", {}).keys()
                ),
                "entity_ids": sorted(item.entity_id for item in device_entities),
                "foreign_entity_ids": sorted(
                    item.entity_id for item in foreign_entities
                ),
            }
        )

    entry_inventory = [
        {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "observer_id": entry.data.get(CONF_AGENT_ID),
            "entity_count": sum(
                item.config_entry_id == entry.entry_id for item in source_entities
            ),
        }
        for entry in legacy_entries
    ]
    entity_inventory = [
        {
            "entity_id": item.entity_id,
            "unique_id": item.unique_id,
            "platform": item.platform,
            "domain": item.domain,
            "config_entry_id": item.config_entry_id,
            "config_subentry_id": getattr(item, "config_subentry_id", None),
            "device_id": item.device_id,
            "disabled_by": (
                item.disabled_by.value if item.disabled_by is not None else None
            ),
            "area_id": item.area_id,
            "name": getattr(item, "name", None),
            "original_name": getattr(item, "original_name", None),
            "icon": getattr(item, "icon", None),
            "original_icon": getattr(item, "original_icon", None),
            "labels": sorted(getattr(item, "labels", set())),
        }
        for item in sorted(source_entities, key=lambda item: item.entity_id)
    ]

    return {
        "mode": "read_only",
        "status": "blocked" if blocked_reasons else "review_required",
        "mutation_performed": False,
        "legacy_entry_count": len(legacy_entries),
        "parent_entry_count": len(integration_entries) - len(legacy_entries),
        "entries": entry_inventory,
        "entities": entity_inventory,
        "orphaned_entities": [
            {
                "entity_id": item.entity_id,
                "unique_id": item.unique_id,
                "config_entry_id": item.config_entry_id,
                "device_id": item.device_id,
            }
            for item in sorted(orphaned_entities, key=lambda item: item.entity_id)
        ],
        "devices": device_inventory,
        "clients": client_inventory,
        "merge_plan": merge_plan,
        "snapshot_fingerprint": snapshot_fingerprint,
        "blocked_reasons": sorted(set(blocked_reasons)),
        "warnings": [
            "This inventory does not authorize migration or cleanup.",
            "Entity IDs, unique IDs, areas, and disabled states require manual review.",
            "Duplicate per-observer client devices require metadata review before consolidation.",
            "Entity and device names, icons, areas, labels, and disabled states are inventoried for preservation.",
            "Conflicting device metadata must be resolved before any future consolidation.",
            "Credentials and connection data are intentionally excluded.",
        ],
    }


async def async_build_migration_inventory(hass: HomeAssistant) -> dict[str, Any]:
    """Read current config, device, and entity registries without changing them."""
    entries = hass.config_entries.async_entries(DOMAIN)
    devices = list(dr.async_get(hass).devices)
    entities = list(er.async_get(hass).entities.values())
    return build_migration_inventory(entries, devices, entities)


def build_migration_preflight(
    inventory: dict[str, Any], reviewed_fingerprint: str
) -> dict[str, Any]:
    """Describe whether a reviewed plan is still current; never mutate registries."""
    current_fingerprint = inventory.get("snapshot_fingerprint")
    reasons: list[str] = []
    if inventory.get("status") == "blocked":
        reasons.append("inventory_blocked")
    if inventory.get("legacy_entry_count", 0) < 1:
        reasons.append("no_legacy_entries_to_migrate")
    if not reviewed_fingerprint or current_fingerprint != reviewed_fingerprint:
        reasons.append("snapshot_changed_or_unreviewed")
    if any(item.get("status") == "blocked" for item in inventory.get("merge_plan", [])):
        reasons.append("client_merge_blocked")
    return {
        "schema_version": 1,
        "mode": "preflight_only",
        "ready_for_execution": not reasons,
        "mutation_performed": False,
        "reviewed_fingerprint": reviewed_fingerprint or None,
        "current_fingerprint": current_fingerprint,
        "blocked_reasons": reasons,
        "required_safeguards": [
            "create_and_verify_full_registry_backup",
            "write_durable_migration_journal_before_mutation",
            "apply_one_idempotent_registry_change_at_a_time",
            "verify_each_change_against_expected_state",
            "rollback_from_journal_on_any_failure",
            "retain_legacy_config_entries_until_parent_runtime_verified",
            "require_separate_explicit_cleanup_confirmation",
        ],
    }


def build_migration_journal_proposal(
    inventory: dict[str, Any],
    reviewed_fingerprint: str,
    migration_id: str,
) -> dict[str, Any]:
    """Build a journal proposal and before-image; do not persist or apply it."""
    preflight = build_migration_preflight(inventory, reviewed_fingerprint)
    if not migration_id.strip():
        raise ValueError("migration_id must not be empty")

    steps = []
    for index, client_plan in enumerate(inventory.get("merge_plan", []), start=1):
        steps.append(
            {
                "step_id": f"{migration_id}:client:{client_plan['client_mac']}",
                "sequence": index,
                "client_mac": client_plan["client_mac"],
                "status": "not_started",
                "planned_device_action": client_plan["device_action"],
                "planned_entity_actions": client_plan["entity_actions"],
                "verified_after_step": False,
            }
        )

    return {
        "schema_version": 1,
        "migration_id": migration_id,
        "status": "blocked" if not preflight["ready_for_execution"] else "prepared",
        "persisted": False,
        "mutation_performed": False,
        "source_fingerprint": inventory.get("snapshot_fingerprint"),
        "reviewed_fingerprint": reviewed_fingerprint or None,
        "preflight": preflight,
        "backup": {
            "status": "not_created",
            "complete": False,
            "required_before_mutation": True,
            "config_entry_data_included": False,
            "credentials_exposed": False,
            "required_scope": [
                "complete_config_entry_data_and_options",
                "device_registry_records",
                "entity_registry_records",
                "related_area_and_label_references",
            ],
        },
        "before_image": {
            "entries": inventory.get("entries", []),
            "devices": inventory.get("devices", []),
            "entities": inventory.get("entities", []),
            "orphaned_entities": inventory.get("orphaned_entities", []),
        },
        "steps": steps,
        "rollback": {
            "strategy": "restore_exact_before_image_in_reverse_step_order",
            "required": True,
            "verified": False,
            "cleanup_allowed": False,
        },
        "notice": (
            "Proposal only. This journal has not been persisted and no registry "
            "or config entry has been changed."
        ),
    }
