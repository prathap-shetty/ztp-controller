import shutil
from ipaddress import IPv4Interface

import pytest

from app.errors import InvalidIntent
from app.models.contracts import DeviceIntent
from app.services.hashing import stable_hash
from app.services.templates import render_template


def interface(name, device=1, tags=(), description="", label=""):
    return {
        "id": hash(name) % 1000,
        "name": name,
        "device": {"id": device},
        "description": description,
        "label": label,
        "tags": [{"id": 1, "name": tag.title(), "slug": tag} for tag in tags],
    }


def address(value, name, device=1, kind="dcim.interface"):
    return {
        "id": hash(value) % 1000,
        "address": value,
        "assigned_object_type": kind,
        "assigned_object": {"id": 1, "name": name, "device": {"id": device}},
    }


def test_reads_interfaces_with_addresses_or_tags(records, netbox):
    records["interfaces"] += [
        interface("Loopback0", description="router id"),
        interface("Ethernet1/2", tags=["uplink", "fabric"]),
        interface("Ethernet1/1", tags=["uplink"]),
        interface("Ethernet1/3"),  # neither address nor tag: omitted
    ]
    records["addresses"] += [
        address("10.30.30.1/24", "Loopback0"),
        address("10.31.0.1/31", "Ethernet1/1"),
        address("10.99.0.1/24", "Ethernet1/3", device=2),  # another device
        address("10.98.0.1/24", "vlan10", kind="virtualization.vminterface"),
    ]
    intent = netbox[0].get_device_intent("1")
    assert [i.name for i in intent.interfaces] == ["Ethernet1/1", "Ethernet1/2", "Loopback0"]
    loopback = intent.interface_map()["Loopback0"]
    assert loopback.address == IPv4Interface("10.30.30.1/24")
    assert str(loopback.address.netmask) == "255.255.255.0"
    assert loopback.description == "router id"
    assert intent.interface_map()["Ethernet1/2"].tags == ("fabric", "uplink")
    assert intent.interface_map()["Ethernet1/2"].address is None
    # Saved intent reloads unchanged; interfaces now count towards the intent hash.
    dumped = intent.model_dump(mode="json")
    assert dumped["interfaces"][2]["ipv4"] == ["10.30.30.1/24"]
    assert DeviceIntent.model_validate(dumped) == intent
    calls = [c for c in netbox[1] if c.url.path == "/api/ipam/ip-addresses/"]
    assert calls[0].url.params["device_id"] == "1" and calls[0].url.params["family"] == "4"


def test_intent_hash_unchanged_without_extra_interfaces(records, netbox):
    before = netbox[0].get_device_intent("1")
    records["interfaces"].append(interface("Ethernet1/9"))
    after = netbox[0].get_device_intent("1")
    assert stable_hash(before.model_dump(mode="json")) == stable_hash(after.model_dump(mode="json"))
    assert "interfaces" not in after.model_dump(mode="json")


def test_reads_labelled_interfaces_without_addresses_or_tags(records, netbox):
    records["interfaces"] += [
        interface("GigabitEthernet2", label="spine-a-uplink"),
        interface("GigabitEthernet4"),
    ]
    intent = netbox[0].get_device_intent("1")
    labelled = [(i.name, i.label) for i in intent.interfaces]
    assert labelled == [("GigabitEthernet2", "spine-a-uplink")]
    # Unlabelled interfaces serialize without the key, as before label support.
    records["interfaces"][-2] = interface("Loopback0", tags=["x"])
    dumped = netbox[0].get_device_intent("1").model_dump(mode="json")
    assert "label" not in dumped["interfaces"][0]
    assert DeviceIntent.model_validate(dumped).interfaces[0].label == ""


@pytest.mark.parametrize(
    "bad",
    [
        interface("Loopback0", tags=["x"], description="ok\nusername evil"),
        interface("Loop back", tags=["x"]),
        interface("Loopback0", tags=["bad tag"]),
        interface("Loopback0", label="up\nlink"),
    ],
)
def test_unsafe_interface_values_fail_closed(records, netbox, bad):
    records["interfaces"].append(bad)
    with pytest.raises(InvalidIntent) as exc:
        netbox[0].get_device_intent("1")
    assert exc.value.code == "invalid_interface"
    assert "evil" not in exc.value.message


@pytest.fixture
def xe(tmp_path):
    shutil.copy("templates/cisco/iosxe_lite.j2", tmp_path / "iosxe_lite.j2")
    roles = tmp_path / "roles" / "iosxe"
    roles.mkdir(parents=True)
    (roles / "cpe.j2").write_text(
        "{% set lo = interfaces['Loopback0'] %}\n"
        "interface Loopback0\n"
        " description {{ lo.description }}\n"
        " ip address {{ lo.address.ip }} {{ lo.address.netmask }}\n"
        "{% for i in interfaces.values() if 'uplink' in i.tags %}\n"
        "interface {{ i.name }}\n"
        "{% endfor %}\n"
    )
    return tmp_path / "iosxe_lite.j2"


def test_role_template_renders_interface_addresses(records, netbox, xe):
    records["interfaces"] += [
        interface("Loopback0", description="configured-by-ztp role template"),
        interface("GigabitEthernet2", tags=["uplink"]),
    ]
    records["addresses"].append(address("10.30.30.1/24", "Loopback0"))
    intent = netbox[0].get_device_intent("1")
    management = {"interface": "GigabitEthernet1", "address": IPv4Interface("10.10.10.5/24")}
    config, _ = render_template(
        xe,
        "iosxe",
        "cpe",
        hostname="edge-1",
        password="TestPassword123",
        management=management | {"gateway": "10.10.10.1"},
        interfaces=intent.interface_map(),
    )
    assert (
        "interface Loopback0\n description configured-by-ztp role template\n"
        " ip address 10.30.30.1 255.255.255.0\ninterface GigabitEthernet2\n"
    ) in config
    with pytest.raises(InvalidIntent) as exc:
        render_template(
            xe,
            "iosxe",
            "cpe",
            hostname="edge-1",
            password="TestPassword123",
            management=management | {"gateway": "10.10.10.1"},
            interfaces={},
        )
    assert exc.value.code == "template_value_missing"
