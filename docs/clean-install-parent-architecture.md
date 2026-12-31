# Clean-install parent-entry architecture

## Decision

This implementation starts from the repository's original `main` branch and targets a
fresh Home Assistant installation of this integration. Existing OpenWrt Presence
config entries, devices, entities, and entity history are not migrated or preserved.
The user removes the existing integration from Home Assistant before installing this
implementation.

Do not add legacy-entry compatibility, entity-ID migration, migration previews,
registry cleanup, or integration-specific backup/restore code.

## Home Assistant ownership model

One integration installation is represented by one parent Config Entry.

```text
OpenWrt Presence (parent Config Entry)
├── Observer Subentry: AP 1
│   └── Observe device: AP 1
│       └── Observer Status entity
├── Observer Subentry: AP 2
│   └── Observe device: AP 2
│       └── Observer Status entity
├── Client device: MAC A
│   ├── AP 1 Presence
│   ├── AP 2 Presence
│   └── Global Presence
└── Client device: MAC B
    ├── AP 1 Presence
    ├── AP 2 Presence
    └── Global Presence
```

All client entities are owned by the parent Config Entry and attached to exactly one
Client device per MAC address. Client entities are not owned by an observer subentry.
Each observer's diagnostic device and status entity are associated with that observer
subentry.

## Configuration and discovery

- The first manual or Zeroconf setup creates the parent Config Entry and its first
  Observer Subentry.
- Additional APs are added as Observer Subentries under the existing parent entry.
- Zeroconf discovery must join the existing parent entry when the discovered stable
  agent identity is not already configured there; it must not create a second parent
  entry for the same integration installation.
- Reject duplicate observer identities and duplicate endpoints where they would
  represent the same observer.
- Each observer stores its own endpoint, credentials, TLS policy, and stable agent ID.
- Removing an observer unloads only that observer and its AP-specific entities;
  global aggregation recalculates from the remaining configured observers.
- Removing the parent entry unloads every observer and all client entities.

## Runtime model

- Maintain one independent connection manager and state store per observer subentry.
- Start, reconnect, authenticate, and unload observers independently.
- A failed observer must not stop healthy observers from reporting.
- Keep the existing push-only protocol. Do not add polling, integration-side debounce,
  or departure delays.
- Transport errors, integrity errors, and invalid snapshots make only the affected
  observer unavailable. They must never be converted into an absent-client report.

## Client identity and entities

- A client is keyed by its normalized MAC address.
- Create one Home Assistant Client device for each MAC, shared across all observers.
- For each client, expose one AP-specific presence entity per configured observer and
  exactly one Global Presence entity.
- Keep all Client device entities under the parent Config Entry.
- Keep Observer/Observe diagnostic devices separate from Client devices.
- New tracker entities remain disabled by default unless the product decision changes
  explicitly.

## Global Presence aggregation

Evaluate only configured observers and their latest authoritative states:

1. If at least one available observer reports the client present, Global Presence is
   present.
2. Global Presence is absent only when every configured observer is available and
   authoritatively reports absent (including authoritative omission from a complete
   snapshot, where the protocol defines omission as absent).
3. An unavailable observer is unknown, never absent.
4. If no observer reports present and at least one available observer reports unknown,
   Global Presence is unknown unless another configured observer is unavailable; in
   that case the result remains unknown.
5. If no observer has a usable state, Global Presence is unavailable.
6. An empty observer set is not a valid running parent configuration.

The implementation must encode these rules in a pure aggregation function and test all
combinations, including observer removal and recovery after reconnect.

## Fresh-install procedure

1. In Home Assistant, open Settings → Devices & services.
2. Open the existing OpenWrt Presence integration.
3. Remove that integration and confirm removal.
4. Restart Home Assistant if the UI requests it or the integration remains loaded.
5. Install the new clean-install build through the chosen distribution method.
6. Add the first AP and verify its Observe device and status entity.
7. Add the second AP under the same parent integration.
8. Verify that each AP has its own Observe device, while a discovered client has one
   Client device with AP-specific entities and one Global Presence entity.

This procedure removes the existing integration configuration from Home Assistant.
It does not authorize deleting unrelated integrations, devices, entities, or registry
records. No code in this project should perform broad registry cleanup.

## Acceptance criteria

- Setup creates one parent Config Entry, not one entry per AP.
- Every AP is represented by one Observer Subentry.
- A duplicate AP/agent cannot create a duplicate subentry.
- Every configured observer has an independent runtime and diagnostic device.
- A MAC produces exactly one Client device regardless of how many APs observe it.
- Client entities are parent-entry-owned; observer diagnostics are subentry-owned.
- Each MAC has one per-observer presence entity and exactly one global entity.
- Global aggregation follows the rules above and never treats unavailability as absence.
- Adding or removing an observer updates entities and aggregation without duplicating
  Client devices.
- Unloading the parent stops all observer tasks and unloads all platforms.
- Tests, Ruff, mypy, Hassfest, and HACS validation pass before a release is offered.
- No migration or legacy compatibility code is present.
