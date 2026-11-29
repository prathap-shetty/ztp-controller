import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.errors import InventoryDenied
from app.main import create_app
from app.reprovision import prepare_reprovision
from app.settings import Settings

pytestmark = pytest.mark.postgres
TOKEN = "unknown-feed-test-token-123456"


def unknown(observed, serial):
    return observed | {"serial_number": serial}


@pytest.fixture
def client(settings, netbox, db, monkeypatch, records):
    provider = netbox[0]
    known = records["observed"]["serial_number"]
    lookup = provider.get_device_by_serial

    def by_serial(serial):
        if serial != known:
            raise InventoryDenied("serial_not_found", "Chassis serial was not found in inventory")
        return lookup(serial)

    monkeypatch.setattr(provider, "get_device_by_serial", by_serial)
    settings = settings.model_copy(update={"unknown_devices_token": SecretStr(TOKEN)})
    with TestClient(create_app(settings, provider, db)) as client:
        yield client


def feed(client, token=TOKEN):
    return client.get("/api/v1/unknown-devices", headers={"Authorization": f"Bearer {token}"})


def test_feed_lists_unknown_serials_once_with_reported_identity(client, records):
    observed = records["observed"]
    for serial in ("NEW0000001", "NEW0000002", "NEW0000001"):
        assert (
            client.post("/api/v1/ztp/register", json=unknown(observed, serial)).status_code == 403
        )
    devices = feed(client).json()["devices"]
    assert sorted(d["serial"] for d in devices) == ["NEW0000001", "NEW0000002"]
    first = next(d for d in devices if d["serial"] == "NEW0000001")
    assert first["count"] == 2
    assert first["first_seen"] <= first["last_seen"]
    assert (first["vendor"], first["platform"], first["model"]) == (
        observed["vendor"],
        observed["platform"],
        observed["model"].upper(),
    )
    assert set(first) == {
        "serial",
        "vendor",
        "platform",
        "model",
        "first_seen",
        "last_seen",
        "count",
    }


def test_feed_requires_its_own_token(client):
    assert client.get("/api/v1/unknown-devices").status_code == 401
    assert feed(client, "wrong-token-wrong-token-1234").status_code == 401


def test_feed_disabled_without_token(settings, netbox, db):
    with TestClient(create_app(settings, netbox[0], db)) as client:
        assert feed(client).status_code == 404


def test_registered_serial_leaves_feed(client, records):
    observed = records["observed"]
    client.app.state.repository.record_registration_failure(
        observed["serial_number"],
        "inventory_lookup",
        InventoryDenied("serial_not_found", "Chassis serial was not found in inventory"),
    )
    assert [d["serial"] for d in feed(client).json()["devices"]] == [observed["serial_number"]]
    # The operator assigned the serial in inventory; the device now registers.
    assert client.post("/api/v1/ztp/register", json=observed).status_code == 200
    assert feed(client).json()["devices"] == []
    # Reset archives the attempt serial; the stale failure must not come back.
    prepare_reprovision(client.app.state.db, observed["serial_number"])
    assert feed(client).json()["devices"] == []


def test_other_failures_are_not_listed(client, records):
    client.app.state.repository.record_registration_failure(
        "OTHER00001", "intent_lookup", InventoryDenied("ztp_disabled", "ZTP is not enabled")
    )
    assert feed(client).json()["devices"] == []


@pytest.mark.parametrize("token", ["short", "x" * 30 + " y", "operator-test-token-123456"])
def test_feed_token_validation(settings, token):
    with pytest.raises(ValidationError):
        Settings(
            **settings.model_dump(exclude={"dashboard_token", "unknown_devices_token"}),
            dashboard_token="operator-test-token-123456",
            unknown_devices_token=token,
        )
