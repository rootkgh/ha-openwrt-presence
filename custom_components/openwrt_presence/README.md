# OpenWrt Presence integration package

This directory is the installable Home Assistant custom component. The
integration package is distributed by HACS from this repository, or as a
versioned ZIP attached to a GitHub release.

## HACS installation

1. Open **HACS → Integrations**.
2. Open the menu and choose **Custom repositories**.
3. Add `https://github.com/rootkgh/ha-openwrt-presence` with category
   **Integration**.
4. Find **OpenWrt Presence**, download it, and restart Home Assistant.
5. Add the integration under **Settings → Devices & services → Add integration**.

## Manual installation

Copy the complete `custom_components/openwrt_presence` directory into
`/config/custom_components/openwrt_presence`, then restart Home Assistant.

For configuration, observer setup, tracker behavior, and troubleshooting, see
the [repository installation guide](../../docs/installation.md) and
[main README](../../README.md).
