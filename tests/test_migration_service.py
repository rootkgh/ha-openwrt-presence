"""Tests for the migration preview service."""

from custom_components.openwrt_presence import async_setup
from custom_components.openwrt_presence.const import DOMAIN, SERVICE_MIGRATION_PREVIEW


async def test_migration_preview_service_is_read_only(hass):
    """The service returns a report and does not change config entries."""
    assert await async_setup(hass, {})
    before = hass.config_entries.async_entries(DOMAIN)

    report = await hass.services.async_call(
        DOMAIN,
        SERVICE_MIGRATION_PREVIEW,
        {},
        blocking=True,
        return_response=True,
    )

    assert report["mode"] == "read_only"
    assert report["mutation_performed"] is False
    assert hass.config_entries.async_entries(DOMAIN) == before
