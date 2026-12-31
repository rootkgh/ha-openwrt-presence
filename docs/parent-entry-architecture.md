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
supported by a compatibility runtime and tracker entity path until an
explicit, tested migration is available. The compatibility path retains the
legacy observer-scoped tracker unique IDs and recovers registered MACs from
the entity registry even when the observer is offline. It does not create a
parent entry automatically alongside legacy entries.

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
is proven. The first migration deliverable is a read-only dry-run report; it
must inventory all relevant config entries, device registry records, and
entity registry records before mutation. The report must list source entry
IDs and observer identities, every affected entity ID/unique ID and its
current owner, each affected device ID and its config-entry/subentry
associations, and all potential collisions. It must never include bearer
tokens, passwords, or complete connection data. It must not move entities
owned by another integration. If a duplicate client device contains entities
from another integration, migration aborts before changing any registry
record. The dry-run must mark the plan blocked if an observer identity is duplicated,
an entity registry unique ID would collide, a referenced source entry is
missing, a target device/entity association is ambiguous, or any affected
device contains entities from another integration. A clean dry-run is still
not permission to mutate. The eventual migration must be idempotent, record a
complete pre-migration backup, and leave legacy config entries intact until
the new parent entry and all subentries have successfully loaded and verified.
Only then may a separate, explicitly confirmed cleanup step remove old entries. No destructive cleanup is
part of initial setup.

## Implementation and verification gates

1. Implement parent/subentry config flow and tests, including duplicate
   observer prevention and credential validation.
2. Implement multi-observer runtime lifecycle and tests for independent
   startup, disconnect, authentication failure, reload, and removal.
3. Implement parent-level client coordinator, source-specific entities,
   global presence semantics, and single-device registry assertions.
4. Implement diagnostic observer entities with correct subentry ownership.
5. Implement a read-only migration inventory and dry-run report; verify
   collision and foreign-integration detection before any registry mutation.
   Only then implement an explicit, reversible migration with rollback and
   idempotency tests.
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


## Current implementation notes

- The new parent runtime and entity ownership model are implemented on the
  development branch, with independent observer managers and parent-owned
  client trackers.
- Legacy per-observer entries have a compatibility runtime. Their existing
  tracker unique IDs remain observer-scoped; registered client MACs are
  recovered from the entity registry so offline clients are not lost at
  startup.
- No registry migration is currently performed. The old config entries are
  not deleted, and there is no installation or upgrade instruction in this
  branch yet.
- Full CI is still a release gate. A Hassfest/HACS pass does not substitute
  for the complete test, type-check, lint, and release-consistency suite.


## Read-only migration inventory (implemented)

The development branch now includes `migration.py` with
`async_build_migration_inventory(hass)` and a pure inventory builder. It
reads the integration's Config Entries, Device Registry, and Entity Registry;
it does not write to any registry or alter config entries.

The report contains source entry IDs and observer identities, affected entity
IDs/unique IDs and ownership, affected device IDs/areas and registry
associations, plus client groups keyed by MAC. Client groups show which legacy
devices and observer entries currently represent the same MAC and whether
device metadata review is required before consolidation. It deliberately
excludes credentials and connection data. Duplicate observer identities,
missing device records, ambiguous device-to-MAC associations, and devices
containing entities from another integration block the report. A non-blocked
report is still marked `review_required`, not approved for migration.

The read-only Home Assistant action `openwrt_presence.migration_preview` is
implemented, with automated tests for response-only registration and
registry immutability. It has not yet been validated against the user's live
Home Assistant instance or an isolated running HA installation.


### Running the read-only preview (after a validated test installation)

The integration exposes the Home Assistant service
`openwrt_presence.migration_preview`. In Developer Tools → Actions, call
that action with no fields and enable response data. The returned object is a
read-only inventory. A `blocked` result means no migration should be planned;
`review_required` means the inventory still requires manual review and is
not approval to migrate. This preview service does not change config entries,
devices, entities, or registry ownership.

Do not run this action against the live installation until a separate test
instance has validated the service against the exact Home Assistant release.

### Read-only client merge plan (implemented)

The preview report now includes a deterministic merge_plan for each client
MAC. It proposes one canonical device based on the network-MAC connection and
lists every source tracker entity, its current config-entry owner, and the
intended future parent-entry ownership. The proposal explicitly retains each
entity ID and unique ID, keeps client entities parent-owned (no observer
subentry association), and requires existing registry metadata to be carried
forward. It also records whether multiple source devices need consolidation
and whether conflicting device metadata prevents an automatic choice.

A SHA-256 snapshot_fingerprint is calculated from the relevant source entry,
entity, and device registry metadata. A future write operation must compare
the current inventory fingerprint with the reviewed fingerprint and abort if
anything changed since preview. The fingerprint is a stale-plan guard, not a
backup and not permission to migrate.

The plan remains read-only. It does not create a parent entry, reassign device
or entity ownership, rename entities, merge devices, or remove legacy entries.

### Reversible migration preflight (implemented; execution not implemented)

The read-only inventory fingerprint now includes the source entities' ownership
and user-facing registry metadata, plus source device identifiers, connections,
entry/subentry associations, and attached entity IDs. The fingerprint is
intended to detect a changed source registry between review and a future
migration attempt.

The pure helper build_migration_preflight(inventory, reviewed_fingerprint)
checks that the reviewed fingerprint still matches, the inventory is not
globally blocked, and no client merge plan is blocked. It returns a
preflight-only result with an explicit list of required safeguards. A
conflicting device name, area, disabled state, or hardware metadata therefore
requires a manual choice before that client can proceed; it is never silently
selected or overwritten.

The future transactional implementation must follow this sequence:

1. Rebuild the inventory immediately before any write and compare its
   fingerprint with the reviewed fingerprint. Abort on any difference.
2. Create a complete backup of the relevant Config Entry, Device Registry,
   Entity Registry, and related area/label references. Verify that the backup
   can be read back before proceeding.
3. Persist a migration journal with a unique migration ID, schema version,
   source fingerprint, intended target IDs, exact before-images, and a
   pending status before the first registry mutation.
4. Apply one idempotent change at a time. After each change, read the
   registry back and verify the expected state before marking that journal
   step complete.
5. On any exception or mismatch, stop immediately and restore completed
   steps in reverse order from their exact before-images. Verify the restored
   registry against the backup fingerprint and leave legacy entries intact.
6. Keep the journal and backup until the parent entry, all observers, client
   entities, and aggregate states have passed runtime verification. Cleanup
   is a separate operation requiring explicit confirmation.

No registry-write, backup, rollback, or cleanup operation is implemented by
this preflight helper. It is a safety contract and testable decision gate,
not an executable migration command. The live Home Assistant installation
remains untouched.
\n

The pure helper build_migration_journal_proposal(inventory,
reviewed_fingerprint, migration_id) now produces a non-persistent journal
proposal. It includes the reviewed source fingerprint, registry before-images,
ordered per-client steps, and a reverse-order rollback requirement. It refuses
to mark the proposal prepared if preflight detects a stale fingerprint or any
blocked client. The returned object explicitly states persisted=false and
mutation_performed=false. Its `backup` section also explicitly reports
`status=not_created`, `complete=false`, and
`config_entry_data_included=false`: the public, credential-free inventory is
not a complete backup of connection settings or secrets. A future migration
must create and verify a separate secure local backup of complete Config Entry
data/options plus device/entity registry records and related area/label
references before any mutation. Credentials must never be included in the
preview response or logs. The proposal is not written to disk and cannot
execute registry changes; durable journal storage and actual rollback remain
unimplemented.
\n

### Sensitive backup payload builder (implemented; memory only)

A separate pure helper, `build_secure_migration_backup_payload`, now builds
a detached JSON-compatible before-image for the sensitive portion of a future
backup. Unlike the public preview, it intentionally includes complete
integration Config Entry `data` and `options`, which may contain bearer
tokens or other credentials. It also captures the affected device and entity
registry records, foreign entities attached to affected devices (for restore
context), and referenced area and label records.

The helper validates JSON serialization and fails closed on unsupported
values. Its result is explicitly marked sensitive, not persisted, not
read-back-verified, and mutation-free. It is an internal in-memory building
block only: it is not registered as a Home Assistant action, must never be
logged or returned to a user-facing service, and does not itself create a file, encrypt secrets, or implement restoration.
A separate internal persistence primitive is documented below; it is not yet
wired into the migration workflow. No registry mutation may begin based on this
payload alone. A later step must choose and test a local-only storage method,
verify restrictive access controls and read-back integrity, and prove restore
from a separately isolated Home Assistant instance before any live migration.



### Secure backup persistence primitive (implemented; not wired to migration)

The internal `persist_secure_migration_backup_payload` helper now writes a
complete sensitive payload beneath
`<HA config>/openwrt_presence_backups/`. It rejects incomplete payloads and
unsafe migration IDs, creates the directory with mode `0700`, and stores the
backup with mode `0600`. It writes and fsyncs a temporary file, atomically
links it into its final name without overwriting an existing backup, fsyncs
the directory, then reads the file back and verifies both SHA-256 and parsed
content equality. On verification failure it removes the newly committed
file. Its return value contains only path and integrity metadata, never the
payload or credential values.

This is filesystem access control, not encryption: Config Entry secrets remain
plaintext on disk and are protected by the Home Assistant host's filesystem
permissions. The helper is not exposed as an HA service and is not yet called
by the migration workflow. No live backup has been created, no registry has
been changed, and no migration can proceed from this helper alone. Before
wiring it into migration, tests must cover failure cleanup and symlink/path
handling, and restoration must be validated in an isolated Home Assistant
instance. Backup retention and explicit cleanup also remain unimplemented.


A companion `verify_secure_migration_backup` helper now verifies an existing
backup using a no-follow file open, regular-file and permission checks, the
expected SHA-256 digest, and required payload metadata. It returns metadata
only and explicitly reports `restore_applied=false`. This is integrity
verification, not a restore operation: it does not deserialize registry
records into Home Assistant or write any registry. Tests cover successful
verification, content tampering, and unsafe file permissions. A complete
restore/rollback still requires an isolated HA integration test harness and
must remain separate from the live migration path.
