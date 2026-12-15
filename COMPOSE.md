# All application settings in Compose

For a standalone LAN installation without a reverse proxy, use [compose.standalone.yaml](compose.standalone.yaml). For built-in phone file serving and ordinary reverse-proxy setup, see [PROVISIONING.md](PROVISIONING.md).

Use [compose.yaml](compose.yaml) with a v0.3.0-or-later image. Paste it into Portainer's Web editor, edit its values, and deploy. `x-image`, `x-phone-config`, and `x-phone-settings` are YAML anchors: they let you edit shared values once for both services. Keep both services: one runs the management GUI on the bridge, the other listens for SIP on the voice macvlan. The listener does not receive administrator credentials or the UniFi API key.

## Settings

| Compose setting | Purpose |
| --- | --- |
| `x-image` | `ghcr.io/joshbgosh10592/yealink-pnp-manager:latest`, or a published version |
| `x-phone-config` | Existing host configuration directory mounted at `/config:ro` |
| `PROVISION_URL` | Existing HTTP(S) provisioning URL, including trailing `/` |
| `VOICE_IP` | Reserved/free voice VLAN listener address, also used by the network attachment |
| `VOICE_CIDR` | Voice IPv4 subnet |
| `PROFILES_JSON` | JSON object mapping profile names to existing relative `.cfg` targets |
| `DRY_RUN` | `true` for passive/simulation; `false` permits explicitly armed SIP responses |
| `DISPLAY_TIMEZONE` | Examples use `"America/New_York"`. Leave empty or omit for [automatic browser time](#dashboard-time-zone). |
| `PUBLIC_ORIGIN` | HTTPS management origin, without a trailing `/` |
| `ADMIN_USERNAME` | Login name; defaults to `admin` |
| `ADMIN_PASSWORD` | Your password, 8–256 characters; replace the shipped placeholder |
| `ALLOW_SYMLINK_WRITES` | Explicit enable for applying approved MAC links; also requires live mode and a writable config mount |
| `PROVISION_HTTP_ENABLED` | Enable the listener's built-in read-only file server and direct audit; see [PROVISIONING.md](PROVISIONING.md) |
| `PROVISION_HTTP_PORT` | Listener HTTP port, default 8080 |
| `PROVISION_HTTP_TRUSTED_PROXIES` | Optional proxy container name/IP/CIDR; empty for direct IP access |
| `PROVISION_HTTP_PROXY_ONLY` | v0.3.8+. Only the named proxy or individual proxy IP can fetch files. Apply client restrictions on that proxy and omit PROVISION_HTTP_ALLOWED_CIDRS. |
| `PROVISION_HTTP_ALLOWED_CIDRS` | Optional allowed client subnets; defaults to VOICE_CIDR |
| `ALLOW_HTTP_MANAGEMENT` | Explicit direct LAN HTTP opt-in; false by default |
| `PROVISION_LOG_DIR` | Optional read-only Caddy access-log directory in the web container; blank disables import. See [FILE_DOWNLOADS.md](FILE_DOWNLOADS.md) for the shared mount and Caddy setup |
| `UNIFI_ORIGIN` | Local UDM HTTPS origin; empty string disables integration |
| `UNIFI_API_KEY` | Local Integration API key, entered directly here |
| `UNIFI_SITE_ID` | Optional site UUID for manual JSON overrides; omit for GUI selection |
| `UNIFI_PHONES_JSON` | Optional manual overrides; omit or use `{}` to select ports in the GUI |
| `UNIFI_ALLOW_POWER_CYCLE` | `true` permits separately confirmed PoE actions when `DRY_RUN=false` |
| `UNIFI_VERIFY_TLS` | `true` by default; explicitly set `false` to skip UDM certificate checks while retaining HTTPS (v0.3.2+) |
| `UNIFI_CA_PEM` | Optional trusted CA certificate text for the UDM, entered as a multiline YAML value |
| `networks.management.name` | Existing Caddy bridge name |
| `networks.voice.name` | Existing voice macvlan name |

Quote environment values, especially booleans. For a literal `$` in a password or API key, enter `$$` in Compose so Docker passes a single dollar sign. Credentials in Compose are supported as requested; the app never renders or logs them. Do not publish your personalized stack to the public repository.

Environment settings override the legacy files. An explicit empty `UNIFI_ORIGIN` disables UniFi even if an older settings file is still mounted. Without the new environment settings, existing `AUTH_FILE`, `PROFILES_FILE`, and `UNIFI_CONFIG_FILE` behavior remains supported.

## UniFi example

**Recommended (v0.3.1+):** supply only the origin, API key, optional CA and power-cycle flag, then use **Connect UniFi / select port** on the dashboard. Sites and switches are discovered automatically. The manual UUID/JSON example below remains available as an advanced override; it is not required. GUI mappings are saved in the persistent database.

Enter these values under the **phone-manager** environment block, replacing all examples:

```yaml
UNIFI_ORIGIN: "https://unifi.example.invalid"
UNIFI_API_KEY: "YOUR-LOCAL-INTEGRATION-API-KEY"
UNIFI_SITE_ID: "00000000-0000-4000-8000-000000000001"
UNIFI_PHONES_JSON: >-
  {"020000000001":{"device_id":"00000000-0000-4000-8000-000000000002","port":7,"direct_phone_port":true}}
UNIFI_ALLOW_POWER_CYCLE: "false"
```

Optional private CA trust can also be configured entirely in Compose:

```yaml
UNIFI_CA_PEM: |
  -----BEGIN CERTIFICATE-----
  YOUR-VERIFIED-CA-CERTIFICATE-CONTENTS
  -----END CERTIFICATE-----
```

Use a trusted certificate whose name matches `UNIFI_ORIGIN`. Certificate verification is enabled by default. For a trusted LAN/VPN deployment without certificate management, set `UNIFI_VERIFY_TLS: "false"` and leave `UNIFI_CA_PEM` blank. HTTPS encryption remains, but server identity is not verified; this setting affects only the UniFi connection. No certificate file is required with `UNIFI_CA_PEM`.

If you need to look up UUIDs, open a Portainer console for the web container and run `python -m phone_manager.unifi_inventory` to list sites; then `python -m phone_manager.unifi_inventory --site YOUR-SITE-UUID` for switches and PoE ports. The helper uses the Compose origin, key and CA without printing the key. These are optional read-only lookups, not setup scripts.

UniFi's official client API does not provide the exact phone port. Verify the physical port and enter it in the approved mapping. See [UNIFI.md](UNIFI.md) for the confirmation workflow and limitations.

## Persistent data and existing installations

**Fresh installation:** the template's `phone-data` named volume is initialized automatically with ownership for the non-root app. SQLite, the password hash and a generated session signing key are stored there. The password itself remains supplied only through the environment. Redeploying with the same password preserves login sessions; changing the username/password rotates the signing key and invalidates old sessions.

**Existing installation:** edit your existing stack, rather than creating a second listener. Keep its existing data source for **both** services. For example, replace both `phone-data:/data` lines with your current bind mount `/your/existing/runtime/data:/data`. The existing database is reused in place. Remove the unused `volumes: phone-data:` declaration if desired. Existing installer data already has the app's UID 10001 ownership; do not change ownership of the phone configuration directory.

Enter the current administrator password in Compose to keep using it, or enter a new password to change it. Conversion to environment authentication creates `/data/web-auth.json` and starts a new login session. It does not overwrite the older authentication file or erase inventory. Once profiles and credentials are supplied in Compose, the old `/settings` and `/secrets` mounts are unnecessary, unless you intentionally retain file-based settings.

An arbitrary newly created **host bind** data directory may require UID 10001 permissions. Use the supplied named volume for a fresh no-script deployment, or reuse your existing working bind directory. Do not replace an existing bind with an empty named volume unless you intend to start a new inventory.

## Existing Caddy route

Keep your current management Caddy block, trusted HTTPS certificate and administrator LAN/VPN allowlist. The template retains `yealink-pnp-manager-web:8080` as the upstream alias, so an already configured Caddy needs no change. There are no host-published management ports.

For a new installation, create the management DNS/Caddy route as you would for any other container behind Caddy, using `reverse_proxy yealink-pnp-manager-web:8080`. Restrict it to your administrator LAN/VPN networks. The application does not rewrite another container's Caddyfile. Leave the existing HTTP provisioning site unchanged.

## Enabling live operations

Change the shared `DRY_RUN` to `"false"`. Provisioning still requires an explicit one-shot authorization for each phone. For symlink changes, additionally set `ALLOW_SYMLINK_WRITES: "true"` and change the config mount from `:ro` to `:rw`; existing directory permissions must permit the app's UID 10001 to write links. There is no automatic directory ownership change.

For PoE, additionally set `UNIFI_ALLOW_POWER_CYCLE: "true"`; each physical power cycle still requires review and confirmation. Merely supplying an API key or deploying the stack never restarts a device.

## Releases and latest

Stable version-tag builds publish both the versioned image and `latest` after tests and container smoke checks pass. Publish increasing versions; `latest` identifies the most recently completed stable-tag build, not necessarily the numerically largest tag if old tags are rebuilt. Source pushes to main run checks but do not publish images. Portainer must re-pull/redeploy to install a newer image.

## Exact changes from passive to live

These are runtime settings in the existing Portainer stack editor, not image-build arguments.

In the shared `x-phone-settings` block (inherited by both services):

```yaml
  DRY_RUN: "false"
```

Under `services.phone-manager.environment`:

```yaml
      UNIFI_ALLOW_POWER_CYCLE: "true"
      ALLOW_SYMLINK_WRITES: "true"
```

To apply MAC symlink changes, change the end of `x-phone-config` from `:/config:ro` to `:/config:rw`. The existing directory must also allow the app's UID 10001 to write links. Keep the services' separate `read_only: true` root-filesystem setting. For PoE and provisioning through already-correct links only, `ALLOW_SYMLINK_WRITES` can remain false and the config mount can stay read-only.

Keep your existing UniFi connection settings, including `UNIFI_VERIFY_TLS` as chosen. Update/redeploy the stack. These flags permit actions but do not automatically arm, provision or restart phones. Confirm the profile assignment (which applies its MAC link), arm the device, then separately confirm a PoE restart when ready. Arming requires a phone discovery within the last 15 minutes; if it is stale, first obtain fresh discovery (an explicitly confirmed PoE restart can prompt it), then arm and perform the provisioning restart.

## Permission denied when assigning a profile

A `:rw` mount permits writes through Docker; it does not override Linux ownership or ACLs on the host directory. The app runs as UID 10001. Keep the container root filesystem `read_only: true`; that setting is separate from the writable `/config` bind mount.

On the Docker host, inspect the existing configuration directory with `ls -ldn /your/existing/Yealink`. If the new GUI reports a directory-permission failure, the host administrator can grant the app directory access without changing ownership or permissions of every phone file. On a filesystem with POSIX ACL support, for example:

```sh
sudo setfacl -m u:10001:rwx /your/existing/Yealink
```

Replace the example path with the actual host directory bound to `/config`. This grants access to that directory only; do not recursively chown/chmod all existing phone files or run the app as root to work around it. Parent/nested target directories must remain traversable. If `setfacl` is unavailable or the filesystem does not support ACLs, have the host administrator choose an appropriate shared-group/directory permission instead.

All configured profiles from `PROFILES_JSON` are listed; missing/unsafe targets are marked unavailable. Assigning a profile now applies the MAC symlink in the same confirmed action (v0.3.4+). **None** clears the assignment and removes only its approved MAC symlink. With `DRY_RUN=true` or `ALLOW_SYMLINK_WRITES=false`, the button explicitly simulates and changes neither inventory nor symlinks.

## Dashboard time zone

Both example stacks set Eastern time for everyone. To detect the viewing browser's local time zone dynamically, remove `DISPLAY_TIMEZONE` or use `DISPLAY_TIMEZONE: ""` under `phone-manager.environment`. Both modes account for daylight saving changes. Hover over a converted time to see UTC. Without browser time zone support or JavaScript the default is UTC.

To display the same time zone for all administrators, add `DISPLAY_TIMEZONE: "America/New_York"` under `phone-manager.environment`. Use an IANA zone name. Invalid values stop the web service at startup. This affects dashboard times only. The listener, stored timestamps and authorization deadlines are unchanged.
