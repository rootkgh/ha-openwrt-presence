"""Tests for parent entry and observer subentry setup flows."""

from ipaddress import ip_address
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import FlowResultType

from custom_components.openwrt_presence.config_flow import (
    CONF_OBSERVER_NAME,
    CONF_PARENT_ENTRY_UNIQUE_ID,
    SUBENTRY_TYPE_OBSERVER,
)
from custom_components.openwrt_presence.const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)

from .helpers import AGENT_ID, TOKEN

INPUT = {
    CONF_HOST: "192.0.2.10",
    CONF_PORT: 8787,
    CONF_TOKEN: TOKEN,
    CONF_USE_SSL: False,
    CONF_VERIFY_SSL: True,
    CONF_OBSERVER_NAME: "W1700K",
}
DATA = {**INPUT, CONF_AGENT_ID: AGENT_ID}


async def test_initial_flow_creates_parent_and_first_observer(hass) -> None:
    """The first validated observer is stored as a child of one parent."""
    with (
        patch(
            "custom_components.openwrt_presence.config_flow._validate_input",
            AsyncMock(return_value=(DATA, AGENT_ID)),
        ),
        patch(
            "custom_components.openwrt_presence.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}, data=INPUT
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == CONF_PARENT_ENTRY_UNIQUE_ID
    assert dict(result["result"].data) == {}
    assert len(result["result"].subentries) == 1
    subentry = next(iter(result["result"].subentries.values()))
    assert subentry.subentry_type == SUBENTRY_TYPE_OBSERVER
    assert subentry.unique_id == AGENT_ID
    assert dict(subentry.data) == DATA


async def test_parent_entry_is_unique(hass) -> None:
    """Only one parent entry can be created."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
        data={},
    ).add_to_hass(hass)
    with patch(
        "custom_components.openwrt_presence.config_flow._validate_input",
        AsyncMock(return_value=(DATA, AGENT_ID)),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}, data=INPUT
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_add_second_observer_subentry(hass) -> None:
    """A second validated observer is attached to the existing parent."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
        data={},
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(DATA),
            subentry_type=SUBENTRY_TYPE_OBSERVER,
            title="Observer one",
            unique_id=AGENT_ID,
            subentry_id="observer-one",
        ),
    )
    second_id = "ffeeddccbbaa99887766554433221100"
    second_data = {**DATA, CONF_AGENT_ID: second_id}
    with patch(
        "custom_components.openwrt_presence.config_flow._validate_input",
        AsyncMock(return_value=(second_data, second_id)),
    ):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_OBSERVER),
            context={"source": config_entries.SOURCE_USER},
            data=INPUT,
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == second_id
    assert len(entry.subentries) == 2


async def test_duplicate_observer_subentry_is_rejected(hass) -> None:
    """An observer identity cannot be added twice to one parent."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
        data={},
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(DATA),
            subentry_type=SUBENTRY_TYPE_OBSERVER,
            title="Observer one",
            unique_id=AGENT_ID,
            subentry_id="observer-one",
        ),
    )
    with patch(
        "custom_components.openwrt_presence.config_flow._validate_input",
        AsyncMock(return_value=(DATA, AGENT_ID)),
    ):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_OBSERVER),
            context={"source": config_entries.SOURCE_USER},
            data=INPUT,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_zeroconf_discovery_joins_existing_parent(hass) -> None:
    """A newly discovered AP becomes a subentry of the existing parent."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
        data={},
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(DATA),
            subentry_type=SUBENTRY_TYPE_OBSERVER,
            title="Observer one",
            unique_id=AGENT_ID,
            subentry_id="observer-one",
        ),
    )

    second_id = "ffeeddccbbaa99887766554433221100"
    second_data = {**DATA, CONF_AGENT_ID: second_id}
    discovery = SimpleNamespace(
        properties={"agent_id": second_id, "tls": "false"},
        ip_address=ip_address("192.0.2.11"),
        port=8787,
        name="Observer two",
    )

    with (
        patch(
            "custom_components.openwrt_presence.config_flow._validate_input",
            AsyncMock(return_value=(second_data, second_id)),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=discovery,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_TOKEN: TOKEN, CONF_OBSERVER_NAME: "BE5000"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "observer_added"
    assert len(entry.subentries) == 2
    observer_ids = {subentry.unique_id for subentry in entry.subentries.values()}
    assert AGENT_ID in observer_ids
    assert second_id in observer_ids
    assert any(item.title == "BE5000" for item in entry.subentries.values())


async def test_reconfigure_observer_can_change_ap_name(hass) -> None:
    """The observer reconfigure flow updates the subentry display title."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
        data={},
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(DATA),
            subentry_type=SUBENTRY_TYPE_OBSERVER,
            title="Observer one",
            unique_id=AGENT_ID,
            subentry_id="observer-one",
        ),
    )

    with patch(
        "custom_components.openwrt_presence.config_flow._validate_input",
        AsyncMock(return_value=(DATA, AGENT_ID)),
    ):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_OBSERVER),
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "subentry_id": "observer-one",
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                **INPUT,
                CONF_TOKEN: "",
                CONF_OBSERVER_NAME: "W1700K",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries["observer-one"].title == "W1700K"


async def test_discovery_resolves_parent_created_after_discovery(hass) -> None:
    """Discovery confirmation joins a parent created while the flow was open."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    second_id = "ffeeddccbbaa99887766554433221100"
    second_data = {**DATA, CONF_AGENT_ID: second_id}
    discovery = SimpleNamespace(
        properties={"agent_id": second_id, "tls": "false"},
        ip_address=ip_address("192.0.2.11"),
        port=8787,
        name="Observer two",
    )

    with (
        patch(
            "custom_components.openwrt_presence.config_flow._validate_input",
            AsyncMock(return_value=(second_data, second_id)),
        ),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=discovery,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"

        # Simulate the first/manual setup completing after discovery began.
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=CONF_PARENT_ENTRY_UNIQUE_ID,
            data={},
        )
        entry.add_to_hass(hass)
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(DATA),
                subentry_type=SUBENTRY_TYPE_OBSERVER,
                title="Observer one",
                unique_id=AGENT_ID,
                subentry_id="observer-one",
            ),
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_TOKEN: TOKEN, CONF_OBSERVER_NAME: "BE5000"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "observer_added"
    assert len(entry.subentries) == 2
    observer_ids = {subentry.unique_id for subentry in entry.subentries.values()}
    assert AGENT_ID in observer_ids
    assert second_id in observer_ids
