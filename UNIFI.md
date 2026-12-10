# Optional UniFi PoE controls

**Recommended: configure everything in Compose.** Set `UNIFI_ORIGIN`, `UNIFI_API_KEY`, `UNIFI_SITE_ID`, `UNIFI_PHONES_JSON` and optional `UNIFI_CA_PEM` in the web service environment. See [the Compose example](COMPOSE.md#unifi-example). No key/settings files are required. The file-based procedure below is retained for older installations and users who prefer files.

This integration uses the **local UniFi Network Integration API** on a UniFi OS console. Its request/response shapes were checked against the official Network **11.1.61** OpenAPI specification. No legacy username/password login, cloud relay, switch reboot, persistent port-off command, or automatic restart is used.

The feature is disabled without local configuration. With configuration present, previews perform read-only API queries. Power cycling additionally requires both `DRY_RUN=false` and `UNIFI_ALLOW_POWER_CYCLE=true` on the web service, plus explicit confirmation in the GUI. The listener never receives the API key or makes UniFi calls.

## 1. Deploy the new image through Portainer

Create a new unused version tag/release from current main, wait for its image build to succeed, and update **both** services in your existing stack to that release. Save the current stack and stop it before privately backing up the runtime data directory. There is no separate migration script: startup adds a `poe_actions` table without modifying existing inventory or provisioning tables.

Keep `DRY_RUN: "true"` on both services initially. Add `UNIFI_ALLOW_POWER_CYCLE: "false"` to the **phone-manager web service** environment. Existing `/settings` and `/secrets` read-only directory mounts are reused. No new port, network, or privileged container is needed. The management bridge must be able to reach the UDM's HTTPS endpoint.

## 2. Store the key privately

Create a local Network Integration API key in the console's integration settings. Its permissions must permit listing sites/devices/connected clients and executing a port action. Keep the key out of GitHub, chat and the GUI. Direct Compose environment configuration is supported; the following alternative stores it in a mounted file.

Save it as `secrets/unifi-api-key` under your existing private runtime storage directory, alongside the existing authentication files. The following host command prompts without echoing the key; replace the example directory with your actual runtime storage path:

```sh
sudo python3 - <<'PY'
from pathlib import Path
import getpass, os
root = Path(input('Existing Phone Manager runtime directory: ').strip())
folder = root / 'secrets'
if not folder.is_dir():
    raise SystemExit('Existing secrets directory not found.')
key = getpass.getpass('UniFi API key (hidden): ').strip()
if not key or any(c.isspace() for c in key):
    raise SystemExit('Invalid API key; no file written.')
fd = os.open(folder / 'unifi-api-key', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as f:
    os.fchown(f.fileno(), 10001, 10001)
    f.write(key + '\n')
print('Key saved privately. Existing keys are never overwritten by this command.')
PY
```

## 3. Establish HTTPS trust and find identifiers

Use an HTTPS hostname whose certificate your container trusts. For a private CA, mount its verified PEM certificate under the existing settings directory and use `--ca-file /settings/unifi-ca.pem` in the commands below; also add `"ca_file": "/settings/unifi-ca.pem"` to the JSON settings. Verify the CA/certificate through a trusted administrative channel before installing it. There is no TLS-verification bypass.

Open a console for the **phone-manager** container in Portainer. This helper only reads inventory and prints names, UUIDs and PoE-capable port numbers:

```sh
python -m phone_manager.unifi_inventory --origin https://unifi.example.invalid
```

Choose the intended site's UUID from that output, then list its switches:

```sh
python -m phone_manager.unifi_inventory --origin https://unifi.example.invalid --site YOUR-SITE-UUID
```

Replace the example hostname with your actual UDM hostname. Add the CA option to both commands if needed. The helper does not print the API key or any phone configuration contents.

## 4. Approve the physical phone port

Create `settings/unifi.json` in your existing runtime directory. Replace the example values with your site's values:

```json
{
  "origin": "https://unifi.example.invalid",
  "site_id": "00000000-0000-4000-8000-000000000001",
  "phones": {
    "020000000001": {
      "device_id": "00000000-0000-4000-8000-000000000002",
      "port": 7,
      "direct_phone_port": true
    }
  }
}
```

The phone identifier is its 12-character lowercase MAC without separators. `device_id` is the **switch UUID** from the helper, not its MAC. The port is the physical numbered port shown in UniFi. Confirm the phone is directly attached to that PoE port before setting `direct_phone_port=true`; do not map uplinks, downstream switches or access points. A computer connected through a phone may also briefly lose its network connection. Duplicate mappings to the same port are rejected.

Set the settings file owner to `10001:10001` and permissions to `0600`. It contains local topology, not the API key. Keep it out of GitHub. Settings are read on each action; changes invalidate existing previews.

**Why a mapping?** Network 11.1.61's documented wired-client response includes `uplinkDeviceId` but no port index. The app verifies the connected client's exact MAC, IP and switch and checks that the configured switch/port is online and supplying PoE. It cannot prove the exact physical port, detect a same-switch cable move, or identify every downstream device. Maintain the approved mapping when moving phones. No fallback guesses from SIP or undocumented controller APIs are made.

## 5. Simulate, then explicitly enable live actions

On the dashboard, select **Review PoE restart** for the mapped phone. Check the displayed switch and port, select the confirmation checkbox and choose **Simulate PoE restart**. This records a dry-run result without sending any power command.

To enable live actions, update the existing Portainer stack:

- Set `UNIFI_ALLOW_POWER_CYCLE: "true"` on **phone-manager** only.
- Set `DRY_RUN: "false"` on both web and listener services so their modes agree. This also enables the existing explicitly armed SIP workflow; unarmed phones still receive no replies.
- Symlink-write permission is independent; leave it disabled unless you intend to apply profile links.

Redeploy, then create a **new** preview and confirm the intended phone's port. The button says **Power-cycle this PoE port** in live mode. Active calls will be interrupted. The feature does not automatically arm a phone; for provisioning, assign/apply its profile and arm its one-shot window first, then separately confirm the PoE cycle.

## Audit and failure behavior

- A preview expires in two minutes. A newer preview supersedes the older one for that phone.
- Before sending, the app rechecks configuration, mode, connected client, switch and PoE state.
- Confirmation is consumed durably before network I/O. Duplicate submissions/concurrent clicks cannot resend the command. There is a one-minute per-port cooldown.
- `accepted` means the API returned success, not proof of power cycling, phone startup, config download, or successful Teams calls.
- `outcome_unknown` means a command may have reached UniFi despite a timeout/error. There is no automatic retry. Check the phone and UniFi before creating another preview.
- `claimed` left after a process interruption is also indeterminate and cannot be replayed. `blocked` means pre-send validation failed. `dry_run` sends no command.
- Existing provisioning URL, profiles, DHCP, VLANs and Teams SIP Gateway settings are not modified.

## Verification status and API sources

Automated tests use synthetic topology and mocked transport. They cover confirmation/CSRF, mode gates, expiry, changed mappings, mismatched clients, unavailable/non-PoE ports, concurrent submissions, durable claims, cooldowns, unknown outcomes, TLS verification and redirect rejection. No live UniFi or phone test has been performed from this development workspace. Verify connectivity and simulate against your controller before explicitly authorizing your test phone.

Official specification: https://developer.ui.com/network/v11.1.61/openapi.json

The action is `POST /proxy/network/integration/v1/sites/{siteId}/devices/{deviceId}/interfaces/ports/{portIdx}/actions` with `{"action":"POWER_CYCLE"}` and the `X-API-Key` header. Read-only discovery uses the documented `/sites`, `/devices`, `/devices/{deviceId}`, and filtered `/clients` endpoints.
