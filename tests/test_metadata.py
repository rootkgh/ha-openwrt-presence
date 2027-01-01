"""Source-aware DHCP metadata selection tests."""

from custom_components.openwrt_presence.metadata import select_client_metadata
from custom_components.openwrt_presence.models import parse_snapshot
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import CLIENT_ID, client, snapshot


def make_store(
    *,
    generated_at: str,
    hostname: str = "",
    ip_address: str = "",
) -> ObserverStore:
    """Create one observer store with optional DHCP metadata."""
    raw_client = client()
    raw_client["hostname"] = hostname
    raw_client["ip_address"] = ip_address
    raw_snapshot = snapshot(clients=[raw_client])
    raw_snapshot["generated_at"] = generated_at
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(raw_snapshot), available=True)
    return store


def test_global_metadata_uses_newest_valid_value_per_field() -> None:
    """The global view independently selects the latest hostname and IP."""
    older = make_store(
        generated_at="2026-07-23T12:00:00Z",
        hostname="Old-Name",
        ip_address="192.0.2.10",
    )
    newer = make_store(
        generated_at="2026-07-23T12:05:00Z",
        hostname="New-Name",
        ip_address="192.0.2.20",
    )

    metadata = select_client_metadata({"ap-one": older, "ap-two": newer}, CLIENT_ID)

    assert metadata.hostname == "New-Name"
    assert metadata.ip_address == "192.0.2.20"
    assert metadata.hostname_source == "ap-two"
    assert metadata.ip_address_source == "ap-two"


def test_source_tracker_prefers_local_value_and_falls_back_per_field() -> None:
    """A source tracker uses local data, then the newest other source per field."""
    ap_one = make_store(
        generated_at="2026-07-23T12:05:00Z",
        hostname="AP-One-Name",
        ip_address="",
    )
    ap_two = make_store(
        generated_at="2026-07-23T12:00:00Z",
        hostname="AP-Two-Name",
        ip_address="192.0.2.20",
    )

    metadata = select_client_metadata(
        {"ap-one": ap_one, "ap-two": ap_two},
        CLIENT_ID,
        preferred_source="ap-two",
    )

    assert metadata.hostname == "AP-Two-Name"
    assert metadata.ip_address == "192.0.2.20"
    assert metadata.hostname_source == "ap-two"
    assert metadata.ip_address_source == "ap-two"


def test_empty_source_metadata_does_not_erase_previous_value() -> None:
    """An empty update is treated as unavailable rather than a deletion."""
    store = make_store(
        generated_at="2026-07-23T12:00:00Z",
        hostname="Known-Name",
        ip_address="192.0.2.10",
    )
    raw_client = client()
    raw_client["hostname"] = ""
    raw_client["ip_address"] = ""
    store.update_client(
        __import__(
            "custom_components.openwrt_presence.models", fromlist=["parse_client"]
        ).parse_client(raw_client),
        5,
    )

    metadata = select_client_metadata({"ap-one": store}, CLIENT_ID)

    assert metadata.hostname == "Known-Name"
    assert metadata.ip_address == "192.0.2.10"
