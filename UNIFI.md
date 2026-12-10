# UniFi setup in Portainer Compose

These instructions are for **v0.3.0 or later** and the local UniFi Network API on a UniFi OS console, including a UDM-Pro. All application settings go in your existing stack's **phone-manager → environment** block. No separate key/settings files are required.

## What each parameter means

| Parameter | What to enter | Where to get it |
| --- | --- | --- |
| `UNIFI_ORIGIN` | The local HTTPS address of your UDM, such as `https://unifi.example.invalid` | The address you use to open the UDM directly on your LAN. Include only scheme and hostname/IP, plus port if nonstandard. Do not include `/network`, `/proxy`, or a cloud Site Manager URL. The hostname/IP must match its HTTPS certificate. |
| `UNIFI_API_KEY` | Your local Network Integration API key | Open the UDM's **Network → Integrations** page and create an API key. Depending on the UI, Integrations may be under **Settings → Control Plane**. Use the local Network API integration, not a cloud-only Site Manager key. |
| `UNIFI_SITE_ID` | The site's UUID, for example `00000000-0000-4000-8000-000000000001` | Run the read-only site lookup below; copy the `id` beside your site's name. This is not the site name or the older `default` identifier. |
| `UNIFI_PHONES_JSON` | A JSON mapping of each phone MAC to its approved switch UUID and physical port | Run the switch lookup below to obtain the switch UUID. Find the actual phone port in UniFi and verify the connection. See the complete mapping example below. |
| `UNIFI_ALLOW_POWER_CYCLE` | Start with `"false"` | This is your choice, not a value from UniFi. Change to `"true"` only when ready for separately confirmed live actions. `DRY_RUN` must also be `"false"`. |
| `UNIFI_CA_PEM` | Usually `""`; otherwise the PEM text of the trusted certificate authority for your UDM | Leave blank if the UDM serves a valid publicly trusted certificate. For a private CA, obtain its CA certificate from whoever manages the UDM's certificate and paste the PEM text as shown below. |

An empty `UNIFI_ORIGIN` disables UniFi. Supplying a key never automatically restarts anything. The listener service does not need any of these variables.

## 1. Enter the UDM address and API key

In **Portainer → Stacks → your existing stack → Editor**, edit:

```yaml
      UNIFI_ORIGIN: "https://unifi.example.invalid"
      UNIFI_API_KEY: "PASTE-YOUR-LOCAL-NETWORK-API-KEY-HERE"
      UNIFI_SITE_ID: ""
      UNIFI_PHONES_JSON: '{}'
      UNIFI_ALLOW_POWER_CYCLE: "false"
      UNIFI_CA_PEM: ""
```

Replace the example origin with your actual UDM address. Keep `DRY_RUN: "true"` in the shared settings. At this stage it is fine to leave the site and mappings blank: the lookup helper works without them. The dashboard itself can still load, but its PoE preview will not work until setup is complete.

Create the key while signed into your **local UDM's Network application** as an administrator. Open **Integrations** (or search Settings for Integrations), select the API-key creation option, name it `Phone Manager`, and copy the generated key into `UNIFI_API_KEY`. The key needs access to read sites/devices/connected clients and execute a port action. Use your console's integration documentation for any permission options it offers; labels can differ between versions.

Quote the key. If it contains a literal `$`, write `$$` in Compose so Docker passes a single dollar sign. Do not send your key in chat or commit your personalized stack to the public repository.

Select **Update the stack** to apply these environment values. You must update/redeploy after editing them; the running container does not read unsaved editor contents.

## 2. Resolve certificate trust if necessary

`UNIFI_CA_PEM: ""` uses the container's normal trusted public certificate authorities. A trusted certificate on the **Phone Manager website** does not establish trust for the separate **UDM endpoint**.

For a UDM certificate issued by a private CA, paste that CA's PEM certificate directly into Compose:

```yaml
      UNIFI_CA_PEM: |
        -----BEGIN CERTIFICATE-----
        PASTE-THE-CA-CERTIFICATE-BASE64-LINES-HERE
        -----END CERTIFICATE-----
```

Use the full certificate text including its BEGIN/END lines, with all certificate lines indented beneath `|`. Do not paste a fingerprint, a private key, or the example placeholder text. If needed, multiple issuing CA certificates can be included one after another.

Obtain the CA's public certificate from your certificate administrator or export the issuing certificate from a verified certificate chain in your browser's certificate viewer, choosing PEM/Base-64 encoding. For a genuinely self-signed UDM certificate, that verified self-signed certificate is the trust anchor. Check its identity/fingerprint through a trusted administrative channel before using it. If the certificate has no matching hostname/IP or is expired, adding it here will not fix that: use the correct hostname or replace the UDM certificate.

The app does not have a “skip certificate verification” setting. Update the stack after changing the origin or CA text.

## 3. Find `UNIFI_SITE_ID`

In Portainer, open the **phone-manager web container** (not `phone-listener`), choose **Console**, select `/bin/sh`, and connect. Run:

```sh
python -m phone_manager.unifi_inventory
```

It reads the origin, key and optional CA directly from the environment you just deployed. Example output:

```json
[
  {
    "id": "00000000-0000-4000-8000-000000000001",
    "name": "Main Site"
  }
]
```

Copy the `id` for the intended site into `UNIFI_SITE_ID` in your stack editor. The UUID above is illustrative; use your actual output. The helper performs read-only queries and does not print your API key.

If it reports **UniFi inventory unavailable**, check the origin/HTTPS trust, local API key, permissions and network reachability from the web container. No power-cycle command is sent by this helper. If Python reports that the module is missing, the container is running an older image; deploy v0.3.0 or later.

## 4. Find the switch UUID and physical phone port

In the same web-container console, run the following with the site UUID from step 3:

```sh
python -m phone_manager.unifi_inventory --site YOUR-SITE-UUID
```

Example output:

```json
[
  {
    "id": "00000000-0000-4000-8000-000000000002",
    "name": "Office Switch",
    "poe_ports": [1, 2, 3, 4, 5, 6, 7, 8]
  }
]
```

Choose the switch that directly powers the phone. Its `id` goes in **`device_id` inside the phone mapping**. It is a switch UUID, not a switch MAC, model number or IP address. `poe_ports` lists PoE-capable ports; it does **not** identify which port has your phone.

In UniFi's client list, find the phone by its MAC and inspect its wired connection/switch port. Cross-check the switch's port view and physical cabling. Enter that physical numbered port as `port`. The phone must be directly attached to the approved PoE port; do not map an upstream switch/AP/uplink. A computer plugged through the phone may temporarily lose network access when the phone restarts.

## 5. Populate `UNIFI_PHONES_JSON`

For one phone, enter this under the web-service environment, replacing the sample MAC, switch UUID and port:

```yaml
      UNIFI_PHONES_JSON: >-
        {"020000000001":{"device_id":"00000000-0000-4000-8000-000000000002","port":7,"direct_phone_port":true}}
```

- `020000000001`: the **phone's MAC**, lowercase, without colons or hyphens.
- `device_id`: the **switch UUID** returned in step 4.
- `port`: the physical switch port number, as a number without quotes.
- `direct_phone_port`: JSON `true`, confirming you checked the direct connection.

For several phones, add more entries separated by commas:

```yaml
      UNIFI_PHONES_JSON: >-
        {
          "020000000001":{"device_id":"00000000-0000-4000-8000-000000000002","port":7,"direct_phone_port":true},
          "020000000003":{"device_id":"00000000-0000-4000-8000-000000000002","port":8,"direct_phone_port":true}
        }
```

These are synthetic examples. Do not copy the sample MACs or UUIDs as real site values. Duplicate mappings to the same switch port are rejected.

**Why enter a port manually?** Network 11.1.61's official wired-client response includes the switch (`uplinkDeviceId`) but no port index. The manager checks the connected phone's exact MAC, IP and switch, and verifies that the approved port is online and supplying PoE. It cannot confirm the exact phone port or detect a cable move to another port on the same switch. Update your mapping whenever cabling changes.

## 6. Complete example and simulation

Your web-service block should now look like this, using your actual values:

```yaml
      UNIFI_ORIGIN: "https://unifi.example.invalid"
      UNIFI_API_KEY: "YOUR-ACTUAL-LOCAL-API-KEY"
      UNIFI_SITE_ID: "00000000-0000-4000-8000-000000000001"
      UNIFI_PHONES_JSON: >-
        {"020000000001":{"device_id":"00000000-0000-4000-8000-000000000002","port":7,"direct_phone_port":true}}
      UNIFI_ALLOW_POWER_CYCLE: "false"
      UNIFI_CA_PEM: ""
```

Use the multiline CA value instead of `""` if step 2 requires it. **Update the stack** again to load the site and mappings.

In Phone Manager, find the discovered phone and select **Review PoE restart**. Confirm the displayed switch/port and select **Simulate PoE restart**. This records a dry-run result without changing power.

## 7. Enable live actions when ready

Change `UNIFI_ALLOW_POWER_CYCLE` to `"true"` on the web service and the shared `DRY_RUN` to `"false"` for both services, then update the stack. This also permits the existing explicitly armed SIP workflow; unarmed devices still receive no SIP replies. Symlink-write permission is independent.

Create a new preview. The live button says **Power-cycle this PoE port**. Each action still requires its own confirmation and interrupts any active phone call. For provisioning, assign/apply the profile and arm the phone's one-shot window first, then separately confirm its PoE cycle. Merely deploying or enabling the feature does not restart anything.

## Audit and limitations

- Previews expire after two minutes; newer previews supersede earlier ones for the phone.
- Before sending, the app rechecks settings, mode, connected client, switch and PoE state.
- Confirmation is consumed before network I/O. Duplicate/concurrent submissions cannot resend the command. There is a one-minute per-port cooldown.
- `accepted` means UniFi accepted the request, not proof of a restart, applied configuration or successful Teams calls.
- `outcome_unknown`, or `claimed` after interruption, means a command may have been sent. Check the phone/UniFi before another attempt. There is no automatic retry.
- `blocked` means pre-send validation failed; `dry_run` sends no power command.
- DHCP, VLANs, the provisioning URL, phone configuration contents and Teams settings are not changed.

Automated tests cover the API shapes and safeguards using simulated transport. Live behavior on your UDM/switch has not been verified from the development workspace.

## Older file-based installations

File configuration remains supported when the corresponding environment values are absent: `/settings/unifi.json` can contain `origin`, `site_id`, `phones`, optional `ca_file` and optional `api_key_file`; the default key path is `/secrets/unifi-api-key`. Compose configuration takes precedence. An explicitly blank `UNIFI_ORIGIN` disables UniFi even if that file exists. New deployments should use the steps above.

## Official references

- [Ubiquiti: getting started with the official API](https://help.ui.com/hc/en-us/articles/30076656117655-Getting-Started-with-the-Official-UniFi-API) directs users to the Network Integrations page for local, version-specific documentation.
- [Network 11.1.61 specification](https://developer.ui.com/network/v11.1.61/openapi.json): local base `/proxy/network/integration`; power-cycle action `POST /v1/sites/{siteId}/devices/{deviceId}/interfaces/ports/{portIdx}/actions` with `{"action":"POWER_CYCLE"}` and an `X-API-Key` header.
