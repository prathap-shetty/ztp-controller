# Repository knowledge

## Scope and branch layout

This repository currently packages **ZTP Lite**, a Linux Docker Compose controller
for Cisco NX-OS POAP, image installation and configuration staging, plus opt-in
IOS XR, IOS XE and Arista EOS configuration-only lab support. Lab-verified end to end
on virtual devices: Nexus 9000v 10.5(4)/10.4(3), Catalyst 8000V 17.04.01a, XRv 9000
25.1.1 and vEOS-lab 4.30.7M/4.37.0F; hardware and other releases are not qualified. See `docs/iosxr-configuration-only.md`,
`docs/iosxe-configuration-only.md` and `docs/eos-configuration-only.md`; broader adapter generalization remains in
`docs/multivendor-implementation-plan.md`.

- `main` contains the Lite-only deployment, MIT license and dashboard reset support.
- `codex/ztp-lite-only` preserves the separate Lite branch.
- `codex/full-controller` was restored with Mac/en7 and alternate deployments.
  Check current refs before relying on this branch description.
- Do not merge Lite-only file removals into a full-controller branch, or restore
  alternate deployments onto main, without an explicit request. Compare trees
  before synchronizing branches; preserve branch-specific settings and templates.
- Do not leave temporary worktrees holding main after finishing work. Remove only
  worktrees you created, after checking for uncommitted and ignored files.

## Main entry points

- `compose.lite.yaml`, `.env.lite.example`: Linux deployment and example settings.
- `compose.lite.multi-vlan.yaml`, `examples/multi-vlan/kea.json`: opt-in second
  management VLAN; each VLAN needs its own bootstrap and controller address.
- `deploy/docker/Dockerfile`: application image; preserve non-root readability of
  source files and `alembic.ini` when changing COPY instructions.
- `app/main.py`: FastAPI setup, registration and provisioning endpoints.
- `app/settings.py`: validated settings using the `ZTP_` environment prefix.
- `app/inventory/`: provider interface, factory, NetBox, InfraHub and local YAML.
- `app/models/contracts.py`: normalized device identity and provisioning intent.
- `app/vendors/cisco_nxos.py`, `nxos_version.py`: catalog and release policy.
- `app/services/rendering.py`, `templates/cisco/`: configuration rendering.
- `app/persistence/`, `migrations/`: durable attempts, grants, events and failures.
- `poap/cisco/nxos.py`: NX-OS POAP bootstrap, served as `nxos.py`;
  `scripts/release_nxos_bootstrap.py` generates it with its checksum. Regenerate it
  after bootstrap changes.
- `app/dashboard.py`, `dashboard.html`, `dashboard_auth.py`: dashboard and login.
- `app/reprovision.py`: shared controller reset operation and operator CLI.

## Behavior to preserve

- Inventory sources are `netbox`, `infrahub` and `local-yaml`. Runtime inventory
  providers read inventory; they do not edit source-of-truth records or schemas.
- `ZTP_NETBOX_BRANCH` defaults to `main` when omitted or blank. Non-main values are
  NetBox's eight-character schema IDs, not display names. Send `X-NetBox-Branch`
  on all branch inventory requests; main omits the header and needs no plugin.
- `ZTP_INFRAHUB_BRANCH` also defaults to `main` when omitted or blank. It uses a
  branch name in `/graphql/<branch>` without a trailing slash.
- Attempts retain saved intent. Updating inventory/templates does not silently
  replace an existing attempt; deliberately erased devices can be reprovisioned.
- Reset is available beside View in each device row, with simple confirmation and
  no typed serial. It archives history, revokes old tokens and releases identity
  for a new attempt. It never erases or reboots the switch. Keep authentication,
  action-header checks and stale-attempt protection on the reset endpoint.
- Dashboard login uses a static environment token and an authenticated cookie.
  Do not expose raw tokens, passwords, configurations or inventory error bodies.
- `GET /api/v1/unknown-devices` (`app/unknown_devices.py`) lists `serial_not_found` serials
  with reported vendor/platform/model for a NetBox script to assign. Separate bearer token
  `ZTP_UNKNOWN_DEVICES_TOKEN` (blank disables it); read-only; failures older than an
  attempt for that serial (including archived ones) are omitted. The controller never writes inventory.
- Lite uses HTTP/password login and manual post-boot verification by default. Configuration
  staged does not mean the device rebooted successfully or was independently
  verified. Do not label it verified without evidence.
- Opt-in `ZTP_LITE_VERIFICATION=true` runs `ztp-worker` (`app/services/lite_verification.py`):
  ping, SSH as `admin` with the Lite password, chassis identity and rendered config in
  running/startup config (secret lines skipped). Show commands only. The first SSH host
  key per attempt is pinned in job evidence. Lite failures never set FAILED; they return
  to CONFIGURING with VERIFICATION_FAILED and can be retried from the dashboard.
- Equal/newer supported numeric NX-OS releases can skip installation under policy;
  `10.5(4)` and `10.5(4)M` are equivalent. Unknown suffixes must not be guessed.
- Source validation bypass does not qualify an upgrade path. Preserve image
  checksum/size checks and original image filenames. Existing conflicting image
  files must not be silently overwritten.
- Record specific controller failure reasons without leaking secrets. A controller
  rejection and a switch-side install/replay failure are different failure stages.

## Development and validation

Python 3.12; dependencies are locked with uv. CI is in `.github/workflows/test.yml`.

```bash
uv sync --frozen
uv run ruff check app migrations tests scripts poap
uv run ruff format --check app migrations tests scripts poap
uv run pytest -q tests/unit
```

Full integration tests require `TEST_DATABASE_URL` pointing to a **disposable**
PostgreSQL database. Fixtures apply migrations and clear tables. Never point tests
at a running lab or production database. With that variable configured:

```bash
uv run pytest -q
POSTGRES_PASSWORD=validation-only ZTP_ADMIN_PASSWORD=TestPassword123 \
  docker compose -f compose.lite.yaml --profile dhcp config --quiet
```

Run checks appropriate to the changed behavior. For dashboard JavaScript, check
syntax and exercise changed actions where possible. Do not claim browser or
hardware validation based solely on unit tests or Compose configuration checks.

## Documentation and operations

Start with `README.md` and `docs/ztp-lite-user-guide.md`. Provider details are in
`docs/netbox-inventory.md`, `docs/local-yaml-inventory.md` and `docs/infrahub-inventory.md`. Update examples and
Compose environment forwarding alongside new settings.

Keep firmware, real inventory, `.env` files, API tokens and device credentials out
of commits. Use placeholder data in examples. Preserve ignored local files when
switching branches. MIT covers this project's code; third-party dependencies and
vendor firmware retain their own licenses.

A previous dev-server rebuild was explicitly put on hold. Do not resume remote
lab deployment merely because code changes are complete; wait for the user's
instruction to resume. Never embed lab credentials in this file.

## Role-based Lite templates

- `DeviceIdentity.role` is the optional inventory role slug (NetBox `role`/`device_role`,
  local YAML `device.role`, InfraHub `role` dropdown if its schema has the attribute, detected
  once by introspection). It is omitted from serialization when absent
  so existing intent and plan hashes are unchanged.
- `app/services/templates.py` renders Lite templates; each includes
  `roles/<platform>/<role>.j2` beside it when present. Slugs outside
  `[a-z0-9][a-z0-9_-]*` never select a file. Without a role file, output and template
  revision are those of the common template.
- NetBox intent carries `interfaces`: non-management interfaces with IPv4 addresses,
  tags or a label (name, description, label, tag slugs, IPv4), sorted, omitted when
  empty (and `label` when blank) so other hashes stay stable. Device-type templates
  set labels, not tags; lab role files select uplinks by `-uplink` labels or tags. Templates get them by name; `.address.netmask` gives the mask.
  Missing template values fail with `template_value_missing`. Local YAML and InfraHub
  return none yet.
- Active role files under `templates/` are the lab roles `nxos-leaf`, `nxos-spine`,
  `iosxe-cpe`, `iosxr-wan`, `veos-leaf` and `veos-spine`, committed at the owner's request.
  They apply to every device with that role slug. Add or change active role files only
  when asked; generic examples live in `examples/roles/`.

## IOS XR configuration-only boundaries

- Enable with `ZTP_XR_ENABLED=true` in Lite; `cisco_iosxr` is the default external
  platform label and `iosxr` the canonical identity. Keep NX-OS mapping separate.
- XR inventory omits software intent. Use the real MgmtEth interface and default
  VRF. Do not relax NX-OS management/image contract validation to accommodate XR.
- `app/vendors/cisco_iosxr.py` emits schema-v2 apply-config-only plans without image
  profiles; schema-v1 NX-OS attempts remain unchanged. Never send XR to NX-OS install
  or version-comparison code. No database schema migration is needed for these JSON plans.
- `poap/cisco/iosxr.py` requires Python 3 and Cisco ZtpHelpers. Generate it with
  `scripts/release_xr_bootstrap.py`; this must not replace NX-OS `nxos.py`.
- XR CONFIG_APPLYING and CONFIG_COMMITTED are device reports, not independent
  verification. Management-IP changes may interrupt the callback. Keep the durable
  pending/committed checkpoint and never blindly repeat an uncertain apply.
- Lab-verified on XRv 9000 25.1.1. That release needs: user class `xr-config` in Kea
  (older releases send `exr-config`), the `ztp_netconf` placeholder import, the full
  `MgmtEth` name from `show ipv4 interface brief`, and `setns` given the open file.
  XR 7.2 has no Python 3 and cannot run the bootstrap.

## IOS XE configuration-only boundaries

- Enable with `ZTP_XE_ENABLED=true` in Lite; `cisco_iosxe` is the default external
  label and `iosxe` the canonical identity. XR and XE enablement are independent.
- `app/vendors/config_only.py` is shared by the XR, XE and EOS adapters; all emit
  schema-v2 apply-config plans. `CONFIG_ONLY_LABELS` in contracts lists them.
  Never send any of them to NX-OS install or version-comparison code.
- XE management is a default-VRF `GigabitEthernet`/`TenGigabitEthernet` interface,
  the one holding the ZTP DHCP lease. `Mgmt-vrf` is not supported yet.
- `poap/cisco/iosxe.py` runs in Guest Shell (Python 3.6+, `cli` module); keep it
  free of newer syntax. Generate it with `scripts/release_xe_bootstrap.py`.
- IOS XE applies line by line and saves with `write memory`. A rejected line or
  failed save leaves the `applying` checkpoint; never blindly reapply.
- Lab-verified on Catalyst 8000V 17.04.01a. Day0 Guest Shell networking may lag its
  start (registration retries), it cannot write flash (IOS writes the checkpoint
  markers with `show clock | redirect bootflash:`), and `cli.configure` results name
  no command (the apply is then confirmed in `show running-config`).

## Arista EOS configuration-only boundaries

- Enable with `ZTP_EOS_ENABLED=true` in Lite; `arista_eos` is the default external
  label, `eos` the canonical identity and `arista` the vendor. Observed `eos` must
  pair with vendor `arista`, and Cisco platforms with `cisco`.
- `poap/arista/eos.py` stages `/mnt/flash/startup-config` for the ZTP reboot; it
  does not change the running config and never overwrites an existing file.
  Generate it with `scripts/release_eos_bootstrap.py`. Keep it Python 3.6+.
- Only vEOS/cEOS models with an empty serial fall back to the system MAC as serial.
- Management is a default-VRF `Management` interface; the device must reach the ZTP
  network through `Management1`. Lab-verified on vEOS-lab 4.30.7M and 4.37.0F.

## NetBox/InfraHub NX-OS context plans

- `ZTP_CATALOG_SOURCE=auto` uses inventory-derived NX-OS plans for Lite NetBox and
  Lite InfraHub. Local YAML and non-Lite deployments still use a catalog. `catalog`
  explicitly retains old matching; `netbox-context` requires Lite NetBox and
  `inventory-context` Lite NetBox or InfraHub. Profile IDs are `<provider>-<device id>`;
  keep `netbox-` unchanged so existing NetBox attempt hashes stay stable.
- `app/vendors/netbox_nxos.py` derives the profile from authorized intent and the
  local regular non-empty image size. SHA-256 is checked on the switch. It does not
  manufacture a source allowlist: different-release upgrades require the explicit
  Lite source-validation bypass, or use catalog mode for source-release policy.
- NX-OS software intent is optional: with no `target_nxos`/`image` (InfraHub: no
  `ztp_target_version`/`ztp_image_*`) the plan is `configuration-only` with
  `stage-config` only and no target or profile, under either execution mode. A
  partial software intent fails with `nxos_software_incomplete`.
- When software intent is given, NetBox context mode still requires a non-empty local
  image, even at target.
  Shared catalog matching, image integrity, inventory reauthorization and NX-OS
  execution policy remain in force. XR remains configuration-only.
- Compose mounts the catalog directory by default; local YAML uses lite.json inside.
  Explicit existing ZTP_CATALOG_FILE JSON-file mounts remain supported.
