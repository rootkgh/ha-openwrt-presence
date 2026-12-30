# Installation

This guide describes installation from the personal fork
[`rootkgh/ha-openwrt-presence`](https://github.com/rootkgh/ha-openwrt-presence).
Because this is a personal fork, it is not automatically included in the HACS
default store. Add it as a custom repository before installing.

## HACS installation

1. In Home Assistant, open **HACS → Integrations**.
2. Open the top-right menu and select **Custom repositories**.
3. Enter `https://github.com/rootkgh/ha-openwrt-presence`.
4. Select **Integration** as the category and add the repository.
5. Find **OpenWrt Presence** in HACS and download it.
6. Restart Home Assistant.
7. Open **Settings → Devices & services → Add integration** and select
   **OpenWrt Presence**.

HACS manages subsequent updates. Check the repository's Releases page for the
version and release notes before updating.

## Manual installation

Use this method when HACS is unavailable or when testing a specific release.

1. Download the `openwrt-presence-X.Y.Z.zip` asset from the desired GitHub
   release.
2. Verify the archive against the accompanying `SHA256SUMS` file.
3. Extract the archive. It contains
   `custom_components/openwrt_presence/` at its root.
4. Copy that complete directory to
   `/config/custom_components/openwrt_presence/`.
5. Restart Home Assistant.
6. Add **OpenWrt Presence** under **Settings → Devices & services**.

Do not copy the repository root into `custom_components`; install only the
`openwrt_presence` integration directory.

## Development checkout

For development, copy
`custom_components/openwrt_presence/` from the checked-out branch into the
same Home Assistant custom-components path. Restart Home Assistant after
changing integration code. Development checkouts use the template version
`0.0.0`; installable release ZIPs receive their version from the signed
SemVer release tag.

## Upgrade and rollback

Before replacing a manual installation, back up the existing
`/config/custom_components/openwrt_presence` directory. Install the new
release directory and restart Home Assistant. To roll back, restore the
previous release directory and restart.

For HACS installations, use the repository's version selector to choose an
earlier release, then restart Home Assistant. Review release notes before
downgrading, especially when a release documents config-entry migration
requirements.

## First setup

After installation:

1. Confirm the OpenWrt Presence Agent is running and reachable from Home
   Assistant. Its default API port is `8787`.
2. Retrieve the bearer token locally on the router:
   `cat /etc/openwrt-presence-agent/token`.
3. In the integration setup form, enter the observer host, port, bearer token,
   and TLS settings.
4. Keep the bearer token private. Do not paste it into issue reports or logs.

See the [main README](../README.md) for tracker enablement, multi-router Global
Presence behavior, TLS/privacy, and troubleshooting.
