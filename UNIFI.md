# UniFi discovery and port selection in the GUI

**Requires v0.3.1 or later.** Configure the local UDM address and API key in Compose, then select sites, switches and phone ports in the dashboard. No console commands, site UUID lookup or hand-written phone JSON is required.

## 1. Connect the UDM

Under the **phone-manager web service's environment**, set:

```yaml
      UNIFI_ORIGIN: "https://unifi.example.invalid"
      UNIFI_API_KEY: "YOUR-LOCAL-NETWORK-INTEGRATION-KEY"
      UNIFI_ALLOW_POWER_CYCLE: "false"
      UNIFI_CA_PEM: ""
```

Replace the example hostname with the UDM's local HTTPS hostname/address, without `/network` or other paths. The address must be reachable from the management container. With certificate verification enabled, it must match the UDM's certificate. An API key alone does not identify which console address to connect to.

Create the key in the local **UniFi Network → Integrations** page (some interfaces place it under **Settings → Control Plane → Integrations**). Use a local Network Integration key that permits reading sites, devices and clients, and executing a port action. Do not use a cloud-only Site Manager key. Quote the key; write any literal `$` as `$$` in Compose.

Leave `DRY_RUN: "true"` initially. Omit `UNIFI_SITE_ID` and `UNIFI_PHONES_JSON`, or leave them as `""` and `'{}'`. Update the stack to apply these environment values.

## 2. Discover sites and switches

On the dashboard, find the discovered phone and click **Connect UniFi / select port**.

1. The app queries your UDM for available sites. If exactly one is returned, it loads that site's switches automatically. Otherwise, select the site by name and choose **Load switches**.
2. Select the switch by name and choose **Load PoE ports**.
3. Select the phone's physical numbered PoE port. Check the confirmation that it connects directly to this phone, then click **Save port assignment**.

**Home-page assignment (v0.3.3+):** each phone shows `Assigned Port: Switch Name Port N`, or `Not assigned`. Names are saved when you load the switch list, save a port, or review a restart. For assignments made before this update, click **Load switch name** once; the port selection is preserved. The home page uses saved metadata and does not contact UniFi, so this line describes the assignment, not current port health.

The displayed names and UUIDs come from the API. No UUID needs to be typed or copied. Saving does not cycle power or arm provisioning. The mapping is stored in the existing SQLite database and survives container recreation/updates as long as the same data volume is retained. Nothing is written back into your Compose file.

The save action rechecks that UniFi sees the phone's exact MAC/IP on the chosen switch and that the port is online and supplying PoE. A duplicate assignment of the same port to another phone is blocked. Changing the assignment invalidates an earlier restart preview. Mappings belong to the configured UDM origin and are not reused if you point the app at a different controller address.

**You must still verify the physical port.** The documented Network 11.1.61 client response identifies the switch but not the exact port. This UI discovers available ports; it cannot prove which port has the phone or detect a cable move within the same switch. Check UniFi's client/port view and physical connection. Do not select an uplink or a port powering another switch/AP. A computer connected through the phone may briefly lose network access during a restart.

## 3. Simulate, then enable live actions

Return to the dashboard, choose **Review PoE restart**, verify the saved switch and port, and confirm **Simulate PoE restart**. The history should report `dry_run` without changing power.

When ready, set `UNIFI_ALLOW_POWER_CYCLE: "true"` on the web service and the shared `DRY_RUN: "false"` for both services, then update the stack. Create a new preview and separately confirm **Power-cycle this PoE port**. This interrupts any active phone call. Merely enabling the feature or saving a mapping never restarts a device.

## Combined provisioning and PoE

Save a profile and port mapping first. Use **Review arm & restart** for one phone or **Arm & restart by profile** for every SIP phone assigned to the chosen profile, including devices beyond the dashboard display limit. HTTP-only sightings cannot be armed. Verify every direct port and IP. The UniFi API checks the switch and PoE state but cannot establish the exact physical connection.

Confirm once within five minutes. Keep the browser tab open while it submits each phone in sequence. Each submission rechecks the mapping, live UniFi client, IP, switch, port, profile, symlink, listener and active attempts. Missing mappings are skipped. A failed check blocks that phone. An existing authorization should be cancelled or used with **Review PoE restart only**. Simulation sends no power command and creates no live authorization.

A live submission arms the phone immediately before sending its command. An unknown command outcome may leave it armed. Check the histories and cancel unused attempts before retrying. No automatic retry occurs. Only the reviewed IP and MAC can receive the one-shot response. IP changes require a fresh review. The separate **Arm only** and restart-only controls remain available.

## Connection diagnostics

The selection page and optional inventory helper now distinguish these failures without displaying the API key, response bodies or raw exception details:

| Message | What to check |
| --- | --- |
| API key empty/unavailable | Set `UNIFI_API_KEY` on the web service and update the stack. |
| HTTP 401 | Wrong/revoked key, cloud-only key, or newly edited key not yet deployed. |
| HTTP 403 | Key permissions or console API access restrictions. |
| HTTP 404 | Wrong console address/API path or unsupported local Network API. Use only the HTTPS origin. |
| HTTP 429 | Rate limit; wait before trying again. |
| Certificate verification failed | The UDM's issuing CA is not trusted, or the certificate chain cannot be verified. Supply the verified issuing CA if private. |
| Certificate name does not match | The hostname/IP in `UNIFI_ORIGIN` is absent from the certificate's names. Use a matching hostname or replace the UDM certificate. |
| Certificate expired/not yet valid | Renew the certificate or correct system clocks. |
| CA certificate could not be loaded | `UNIFI_CA_PEM` is malformed, incomplete or not PEM certificate text. |
| Hostname could not be resolved | Container DNS and the hostname in `UNIFI_ORIGIN`. |
| Connection refused | Correct address/port and UDM HTTPS service availability. |
| Connection/discovery timed out | Routing/firewall access from the management bridge, console availability, or unusually large inventory. |
| Invalid API response | Wrong endpoint, a login page/proxy response, or incompatible API output. |

The earlier message “UniFi inventory unavailable” does not identify the cause. Upgrade before using the new diagnostics; do not infer a bad key or certificate solely from that older message. The new GUI shows a **Retry connection** link after a failed lookup.

### Using a local UDM without managing certificates (v0.3.2+)

To explicitly skip the UDM's certificate checks, add this to the web-service environment:

```yaml
      UNIFI_VERIFY_TLS: "false"
      UNIFI_CA_PEM: ""
```

Keep `UNIFI_ORIGIN` as `https://` followed by the UDM address. No internal CA or certificate installation is required. The connection still uses HTTPS encryption, but the app no longer verifies the server's certificate chain, hostname or expiration. Use this only where you accept that a network impersonator could intercept the API key, such as a trusted LAN/VPN. This does not change Caddy or browser HTTPS settings.

Publish/deploy a v0.3.2-or-later image, then update the stack with the new environment value. Older images ignore the new setting. It applies to both GUI discovery/PoE requests and the optional inventory helper. The GUI displays whether verification is enabled. The default remains `"true"`; values other than exactly `"true"` or `"false"` are rejected. CA settings are ignored when verification is disabled.

### Certificate trust in Compose

Leave `UNIFI_CA_PEM: ""` when the UDM endpoint has a valid publicly trusted certificate. Trust for the Phone Manager website does not establish trust for the separate UDM connection.

For a private CA, paste its verified PEM certificate directly into Compose:

```yaml
      UNIFI_CA_PEM: |
        -----BEGIN CERTIFICATE-----
        PASTE-THE-VERIFIED-CA-CERTIFICATE-BASE64-LINES-HERE
        -----END CERTIFICATE-----
```

Use the complete certificate including BEGIN/END lines, not a fingerprint or private key. Obtain it from the administrator who manages the UDM certificate, or export the issuing certificate from a verified browser certificate chain using PEM/Base-64 format. For a genuinely self-signed UDM certificate, that verified self-signed certificate is the trust anchor. Check its identity through a trusted administrative channel before use.

Trusting a certificate does not repair a hostname mismatch or expiration. In particular, connecting by a private IP can fail even after adding a CA if that IP is not covered by the certificate. Verification is enabled by default; the explicit opt-out above is available for trusted local deployments. Redeploy after changes to the origin/key/CA/verification setting.

## Optional Compose mapping overrides

Existing `UNIFI_SITE_ID` and `UNIFI_PHONES_JSON` settings remain supported as advanced overrides. An explicit Compose mapping wins over a saved GUI mapping for that phone. The GUI explains that it is managed in Compose and disables saving changes until you remove that phone's JSON entry and redeploy. Other phone mappings can remain in Compose.

For a GUI-only installation, leave these variables absent or blank/empty. The site is stored with each phone's GUI selection, so phones can be assigned across different accessible sites without a single global site UUID.

The optional read-only console helper still works and now reports the same specific connection diagnostics, but it is no longer required for setup.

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

## Phone names

Choose **Edit name and extension → Fetch name from UniFi**. This read-only lookup uses the mapped site, configured site or single available site. It needs one connected client matching both the MAC and recorded IP. The returned name is saved locally. Clear the manual name and save to display the UniFi name. Fetch again to refresh it after a rename.

An extension is entered manually because the connected client data has no reliable Teams extension field. The lookup never changes the extension or requires enabling power cycling.
