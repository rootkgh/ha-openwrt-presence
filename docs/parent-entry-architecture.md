# Parent config entry architecture

## Status

Design baseline for `feature/parent-entry-architecture`. This document does not
enable the new configuration model and is not an installation instruction.

## Goals

- One Home Assistant config entry represents one OpenWrt Presence installation.
- Each physical observer is represented by one `observer` config subentry.
- An observer subentry owns its observer connection, stream, state store, and
  diagnostic device.
- A client MAC is represented by one device under the parent config entry,
  independent of which observers report it.
- Per-observer presence entities and one aggregate presence entity belong to
  that same client device.
- Removing or losing one observer must not make another observer unavailable
  or fabricate a departure.

## Configuration model

The parent entry has a stable integration-level unique ID and no observer
credentials in its own `data`. Each subentry stores one observer's host, port,
bearer token, TLS settings, and validated agent ID. The agent ID is unique
within the parent entry. Initial setup validates the first observer and
creates the parent entry and first subentry atomically. Subsequent observers
are added through a subentry flow. Zeroconf discovery must route to the
existing parent entry; it must never create a second parent for the same
installation.

Existing installations created by the legacy per-observer flow remain
supported until an explicit, tested migration is available. A parent entry
must not be created automatically alongside legacy entries.

## Runtime model

`OpenWrtPresenceRuntimeData` owns a mapping keyed by subentry ID. Each
observer runtime contains its API client, connection manager, state store,
and validated observer information. Managers are started and stopped
independently. A failed observer remains unavailable without stopping healthy
observers. Platform setup is forwarded once for the parent entry; observer
diagnostic entities are registered with their corresponding
`config_subentry_id`.

A parent-level client coordinator subscribes to all observer stores. Its
source-specific state is keyed by (agent ID, client ID). Global presence uses
only authoritative observations: present if any healthy observer reports
present; absent only when every configured observer is healthy and reports
absent or omits the client from an authoritative snapshot; unknown when a
healthy observer reports unknown and no observer reports present; unavailable
when no authoritative observer state is available. A disconnected observer
must never be treated as absent.

## Device and entity ownership

- Observe devices use the observer identifier and the parent entry plus the
  matching subentry ID.
- Client devices use the normalized network MAC connection and belong to the
  parent entry, without an observer subentry ID.
- Per-observer entities retain stable observer-scoped unique IDs.
- Global entities use a stable MAC-scoped unique ID.
- All entities for a MAC attach to the same Client device.
- Existing entity IDs, names, areas, disabled states, user customizations, and
  history must be preserved wherever possible.

## Migration safety

Migration is a separate phase after the new runtime and entity ownership model
is proven. It must inventory all relevant config entries, device registry
records, and entity registry records before mutation. It must not move entities
owned by another integration. If a duplicate client device contains entities
from another integration, migration aborts before changing any registry
record. The migration is idempotent, records a complete pre-migration backup,
and leaves legacy config entries intact until the new parent entry and all
subentries have successfully loaded and verified. No destructive cleanup is
part of initial setup.

## Implementation and verification gates

1. Implement parent/subentry config flow and tests, including duplicate
   observer prevention and credential validation.
2. Implement multi-observer runtime lifecycle and tests for independent
   startup, disconnect, authentication failure, reload, and removal.
3. Implement parent-level client coordinator, source-specific entities,
   global presence semantics, and single-device registry assertions.
4. Implement diagnostic observer entities with correct subentry ownership.
5. Implement migration analysis and dry-run reporting before any registry
   mutation; add rollback and idempotency tests.
6. Run the repository's full `scripts/check.sh`, Hassfest, and HACS checks.
7. Test against a real Home Assistant instance before recommending upgrade.
8. Publish an upgrade procedure with backup and rollback steps. Do not ask the
   user to remove the existing integration before this gate passes.

## Home Assistant API constraints

Use config subentries as independently managed parts of the parent entry.
Initial config flows can include subentries in `async_create_entry`; later
subentries are added through `ConfigSubentryFlow`. Platforms receive the
subentry ID when adding observer-owned entities. Keep device and entity
registry ownership aligned with the single-entry ownership model supported by
current Home Assistant releases.
