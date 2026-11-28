from ipaddress import IPv4Interface
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import ValidationError

from app.errors import InvalidIntent, InventoryDenied, InventoryUnavailable
from app.inventory.base import InventoryProvider
from app.inventory.diagnostics import invalid_field
from app.models.contracts import (
    CONFIG_ONLY_LABELS,
    CONFIG_ONLY_MANAGEMENT,
    DeviceIdentity,
    DeviceIntent,
    InitialConfiguration,
    InterfaceIntent,
    ManagementAddress,
    SoftwareIntent,
)


def identity(
    record: dict,
    platform_slug: str,
    xr_platform_slug: str = "cisco_iosxr",
    xe_platform_slug: str = "cisco_iosxe",
    eos_platform_slug: str = "arista_eos",
) -> DeviceIdentity:
    if not record.get("platform"):
        raise InvalidIntent("platform_missing", "NetBox device has no platform assigned")
    platforms = {
        eos_platform_slug: "eos",
        xe_platform_slug: "iosxe",
        xr_platform_slug: "iosxr",
        platform_slug: "nxos",
    }
    if record["platform"].get("slug") not in platforms:
        raise InvalidIntent(
            "platform_mismatch", "NetBox platform does not match configured platform slug"
        )
    try:
        return DeviceIdentity(
            id=str(record["id"]),
            name=record["name"],
            serial_number=record["serial"].strip().upper(),
            vendor=record["device_type"]["manufacturer"]["slug"],
            platform=platforms[record["platform"]["slug"]],
            model=record["device_type"]["model"].upper(),
            status=record["status"]["value"],
            role=(record.get("role") or record.get("device_role") or {}).get("slug"),
        )
    except (KeyError, TypeError, AttributeError, ValidationError) as exc:
        raise InvalidIntent(
            "invalid_intent", "NetBox device field is missing or invalid: " + invalid_field(exc)
        ) from exc


class NetBoxInventoryProvider(InventoryProvider):
    def __init__(
        self,
        base_url: str,
        token: str,
        platform_slug: str = "nxos",
        auth_scheme: str = "Token",
        transport=None,
        verify_ssl: bool = True,
        branch: str = "main",
        xr_platform_slug: str = "cisco_iosxr",
        xe_platform_slug: str = "cisco_iosxe",
        eos_platform_slug: str = "arista_eos",
    ):
        self.base_url = base_url.rstrip("/") + "/api/"
        self.platform_slug = platform_slug
        self.xr_platform_slug = xr_platform_slug
        self.xe_platform_slug = xe_platform_slug
        self.eos_platform_slug = eos_platform_slug
        self.slugs = (platform_slug, xr_platform_slug, xe_platform_slug, eos_platform_slug)
        headers = {"Authorization": f"{auth_scheme} {token}", "Accept": "application/json"}
        if branch.strip() and branch.strip() != "main":
            headers["X-NetBox-Branch"] = branch.strip()
        self.client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(10.0),
            follow_redirects=False,
            transport=transport,
            verify=verify_ssl,
        )

    def _get(self, path: str, params=None) -> dict:
        url = urljoin(self.base_url, path)
        base, target = urlsplit(self.base_url), urlsplit(url)
        if (base.scheme, base.netloc) != (
            target.scheme,
            target.netloc,
        ) or not target.path.startswith(base.path):
            raise InventoryUnavailable()
        try:
            response = self.client.get(url, params=params)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Unexpected response")
            return result
        except (httpx.HTTPError, ValueError) as exc:
            raise InventoryUnavailable() from exc

    def _list(self, path: str, params: dict) -> list:
        """All results of a paginated NetBox list."""
        page, results, visited = self._get(path, params), [], set()
        for _ in range(100):
            batch = page.get("results")
            if not isinstance(batch, list):
                raise InventoryUnavailable()
            results.extend(batch)
            next_url = page.get("next")
            if not next_url:
                return results
            if not isinstance(next_url, str) or next_url in visited:
                raise InventoryUnavailable()
            visited.add(next_url)
            page = self._get(next_url)
        raise InventoryUnavailable()

    def _interfaces(self, device_id: str, management: str) -> tuple[InterfaceIntent, ...]:
        """Interfaces other than management that have IPv4 addresses, tags or a label."""
        records = self._list("dcim/interfaces/", {"device_id": device_id, "limit": 1000})
        addresses = self._list(
            "ipam/ip-addresses/", {"device_id": device_id, "family": 4, "limit": 1000}
        )
        try:
            by_name: dict[str, list[IPv4Interface]] = {}
            for record in addresses:
                assigned = record.get("assigned_object") or {}
                if (
                    record.get("assigned_object_type") != "dcim.interface"
                    or str((assigned.get("device") or {}).get("id")) != device_id
                ):
                    continue
                by_name.setdefault(assigned["name"], []).append(IPv4Interface(record["address"]))
            interfaces = []
            for record in records:
                name = record["name"]
                if str(record["device"]["id"]) != device_id or name == management:
                    continue
                tags = sorted(tag["slug"] for tag in record.get("tags") or [])
                ipv4 = sorted(by_name.get(name, []))
                label = record.get("label") or ""
                if tags or ipv4 or label:
                    interfaces.append(
                        InterfaceIntent(
                            name=name,
                            description=record.get("description") or "",
                            label=label,
                            tags=tags,
                            ipv4=ipv4,
                        )
                    )
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise InvalidIntent(
                "invalid_interface", "NetBox interface field is invalid: " + invalid_field(exc)
            ) from exc
        return tuple(sorted(interfaces, key=lambda interface: interface.name))

    def get_device_by_serial(self, serial: str) -> DeviceIdentity:
        page = self._get("dcim/devices/", {"serial": serial, "limit": 100})
        records, visited = [], set()
        for _ in range(100):
            batch = page.get("results")
            if not isinstance(batch, list):
                raise InventoryUnavailable()
            records.extend(batch)
            if len(records) > 1:
                raise InventoryDenied()
            next_url = page.get("next")
            if not next_url:
                break
            if not isinstance(next_url, str) or next_url in visited:
                raise InventoryUnavailable()
            visited.add(next_url)
            page = self._get(next_url)
        else:
            raise InventoryUnavailable()
        if len(records) != 1:
            raise InventoryDenied("serial_not_found", "Chassis serial was not found in inventory")
        device = identity(records[0], *self.slugs)
        if device.serial_number != serial:
            raise InventoryDenied()
        return device

    def get_device_intent(self, device_id: str) -> DeviceIntent:
        if not device_id.isdecimal():
            raise InvalidIntent()
        record = self._get(f"dcim/devices/{device_id}/")
        device = identity(record, *self.slugs)
        try:
            if device.id != device_id:
                raise InvalidIntent()
            context = record["config_context"]
            if context["provisioning"]["ztp_enabled"] is not True:
                raise InventoryDenied("ztp_disabled", "ZTP is not enabled for this device")
            ztp = context["ztp"]
            import re

            # NX-OS software intent is optional, but must be complete when given.
            nxos_software = device.platform == "nxos" and ("target_nxos" in ztp or "image" in ztp)
            if device.platform == "nxos" and nxos_software != (
                "target_nxos" in ztp and "image" in ztp
            ):
                raise InvalidIntent(
                    "nxos_software_incomplete",
                    "NX-OS software intent needs both target_nxos and image, or neither",
                )
            if nxos_software and (
                not isinstance(ztp["image"]["sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", ztp["image"]["sha256"])
            ):
                raise InvalidIntent(
                    "invalid_image_checksum",
                    "Image SHA-256 must be 64 lowercase hex characters without whitespace",
                )
            if device.platform in CONFIG_ONLY_LABELS and any(
                k in ztp for k in ("image", "target_nxos", "software")
            ):
                code, label = CONFIG_ONLY_LABELS[device.platform]
                raise InvalidIntent(
                    code + "_configuration_only", label + " does not accept software intent"
                )
            management = ztp["management"]
            primary = record["primary_ip4"]
            ip_id = str(primary["id"])
            if not ip_id.isdecimal():
                raise InvalidIntent()
            ip_record = self._get(f"ipam/ip-addresses/{ip_id}/")
            assigned = ip_record["assigned_object"]
            # Name the failed check, never inventory values.
            for failed, reason in (
                (
                    ip_record["assigned_object_type"] != "dcim.interface",
                    "primary IPv4 is not assigned to a device interface",
                ),
                (
                    str(assigned["device"]["id"]) != device_id,
                    "primary IPv4 interface belongs to another device",
                ),
                (
                    assigned["name"] != management["interface"],
                    "primary IPv4 interface name differs from ztp.management.interface",
                ),
                (
                    primary["address"] != ip_record["address"],
                    "primary IPv4 address differs from its IP address record",
                ),
            ):
                if failed:
                    raise InvalidIntent("invalid_management_interface", reason)
            interfaces = self._interfaces(device_id, management["interface"])
            return DeviceIntent(
                device=device,
                ztp_enabled=True,
                initial_configuration=(
                    InitialConfiguration.model_validate(ztp["initial_configuration"])
                    if "initial_configuration" in ztp
                    else None
                ),
                management=CONFIG_ONLY_MANAGEMENT.get(device.platform, ManagementAddress)(
                    address=ip_record["address"],
                    gateway=management["gateway"],
                    vrf=management["vrf"],
                    interface=management["interface"],
                ),
                software=None
                if not nxos_software
                else SoftwareIntent(
                    target_version=ztp["target_nxos"],
                    image_name=ztp["image"]["filename"],
                    image_checksum=ztp["image"]["sha256"],
                ),
                interfaces=interfaces,
            )
        except KeyError as exc:
            raise InvalidIntent(
                "missing_ztp_field",
                "Required ZTP context or management field is missing: " + invalid_field(exc),
            ) from exc
        except (TypeError, AttributeError, ValidationError) as exc:
            raise InvalidIntent(
                "invalid_ztp_context",
                "ZTP context or primary management IP is invalid: " + invalid_field(exc),
            ) from exc

    def check_ready(self) -> None:
        self._get("dcim/devices/", {"limit": 1, "exclude": "config_context"})

    def close(self) -> None:
        self.client.close()
