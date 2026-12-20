# Yealink PnP Manager

A small, self-hosted inventory and provisioning assistant for Yealink phones, including optional confirmed UniFi PoE restarts. Includes optional built-in provisioning file serving and download auditing, or works alongside an existing file server. Supports Microsoft Teams SIP Gateway; it is not a PBX.

## Deploy with Portainer

1. Choose [compose.standalone.yaml](compose.standalone.yaml) for direct LAN/IP access, or [compose.yaml](compose.yaml) for an existing HTTPS reverse proxy. Paste it into **Stacks → Add stack → Web editor**.
2. Edit the addresses, existing configuration directory, profiles and administrator password directly in that file.
3. Deploy. Docker pulls the image and creates the persistent data volume. The app initializes its database and login automatically.

**No clone, installer, `.env`, profiles file, credentials file, or migration script is required.** UniFi's API key and mappings can also be entered directly in Compose. See [COMPOSE.md](COMPOSE.md) for the settings and conversion of an existing install.

The built-in file server and standalone HTTP management require **v0.3.6 or later**. Publish a release containing these changes from main and wait for its ARM64/amd64 build before deploying the new settings. The release workflow now publishes both the explicit version and `latest`; `latest` is not created by merely pushing source to main.

You need an existing external voice macvlan and approved phone configuration files. The standalone example creates its own management bridge and needs no Caddy installation. A reverse-proxy deployment uses your existing bridge and an ordinary HTTP upstream route; any suitable proxy can be used. See [PROVISIONING.md](PROVISIONING.md). Nothing changes DHCP, VLANs, Teams settings, or existing model/MAC symlinks during setup.

## Docker Compose example

This [Portainer stack](compose.yaml) starts in passive mode with read-only phone files. It assumes an existing provisioning server, a voice macvlan and an HTTPS reverse proxy pointing to `yealink-pnp-manager-web:8080` on the management network. Replace the sample addresses, network names, profile filenames, mount path and password. For direct LAN access, use [the standalone stack](compose.standalone.yaml).

**Time zone** · The example sets `DISPLAY_TIMEZONE: "America/New_York"` for all administrators. Remove that line or set it to `""` to automatically use each browser’s local time zone. The dashboard falls back to UTC when browser detection is unavailable.

```yaml
# Built-in provisioning and standalone HTTP options require v0.3.6+.
# Paste into Portainer > Stacks > Add stack > Web editor.
# Replace example addresses/paths and ADMIN_PASSWORD before deploying.
# Literal $ in passwords/API keys must be written as $$ in Compose.
x-image: &image ghcr.io/joshbgosh10592/yealink-pnp-manager:latest
x-phone-config: &phone-config /srv/yealink:/config:ro
x-phone-settings: &phone-settings
  PROVISION_URL: "http://provisioning.example.invalid/"
  VOICE_IP: &voice-ip "192.0.2.5"
  VOICE_CIDR: "192.0.2.0/24"
  PROFILES_JSON: '{"staff":"yealink-staff.cfg","common-area":"yealink-common-area.cfg"}'
  DRY_RUN: "true"
  # Optional built-in file serving and automatic HTTP audit (no Caddy logs needed).
  PROVISION_HTTP_ENABLED: "false"
  PROVISION_HTTP_PORT: "8080"
  # Default clients: VOICE_CIDR. Trust only your proxy container name or IP/CIDR.
  PROVISION_HTTP_TRUSTED_PROXIES: ""
  # v0.3.8+ only. To delegate client policy to a trusted proxy, enable this and omit ALLOWED_CIDRS.
  PROVISION_HTTP_PROXY_ONLY: "false"
  # PROVISION_HTTP_ALLOWED_CIDRS: "192.0.2.0/24 198.51.100.0/24"

services:
  phone-manager:
    image: *image
    restart: unless-stopped
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    tmpfs: ["/tmp:size=16m,mode=1777"]
    environment:
      <<: *phone-settings
      DISPLAY_TIMEZONE: "America/New_York"  # Set to "" or omit for automatic browser time
      PUBLIC_ORIGIN: "https://phones.example.invalid"
      ALLOW_HTTP_MANAGEMENT: "false"  # Explicit opt-in for direct LAN HTTP only.
      ADMIN_USERNAME: "admin"
      ADMIN_PASSWORD: "CHANGE-ME-BEFORE-DEPLOYING"
      ALLOW_SYMLINK_WRITES: "false"
      # Optional GUI file-request audit; connect Caddy logs per FILE_DOWNLOADS.md.
      PROVISION_LOG_DIR: ""  # Set /provision-logs and uncomment its mount below.
      # Optional UniFi: leave the origin blank to disable.
      UNIFI_ORIGIN: ""
      UNIFI_API_KEY: ""
      # Select sites, switches and phone ports in the GUI after deployment.
      UNIFI_ALLOW_POWER_CYCLE: "false"
      # Optional PEM CA certificate, as a YAML | multiline string.
      UNIFI_CA_PEM: ""
      UNIFI_VERIFY_TLS: "true"  # Set false to skip UDM certificate checks (v0.3.2+).
    volumes:
      - phone-data:/data
      - *phone-config
      # - /srv/phone-manager/access-logs:/provision-logs:ro
    networks:
      management:
        aliases: [yealink-pnp-manager-web]

  phone-listener:
    image: *image
    command: ["python", "-m", "phone_manager.sip"]
    tmpfs: ["/tmp:size=16m,mode=1777"]
    restart: unless-stopped
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    environment: *phone-settings
    volumes:
      - phone-data:/data
      - *phone-config
    networks:
      # For a reverse proxy, also attach management and set its trusted name above:
      # management:
      #   aliases: [yealink-pnp-manager-files]
      voice:
        ipv4_address: *voice-ip

volumes:
  phone-data:

networks:
  management:
    external: true
    name: caddy_default
  voice:
    external: true
    name: voice_macvlan
```

## Phone inventory

Expand a phone and choose **Open phone web UI** to open its last recorded IP over HTTPS in a new tab. An HTTP link is available for older devices. Verify the IP before signing in, especially for HTTP-only inventory entries. Your browser needs direct access to the phone. YPM does not proxy the connection or supply credentials.

Open **Edit name and extension** on a phone card. Save a local name or fetch one from [UniFi](UNIFI.md). Enter up to 16 digits for an extension, including leading zeros. Both fields live in SQLite under the phone MAC and leave phone and Teams settings unchanged.

The dashboard also checks existing audit history for successful voice-network requests for a MAC-specific .boot or .cfg file. Refresh again if prompted while importing large histories. **HTTP only** identifies an unverified filename match. A nearby model file request from the same IP can suggest an MP54 E2. Directory requests alone cannot identify a phone. Assignment, arming and PoE controls require SIP discovery. Later SIP discovery merges the card by MAC.

## Arm and restart

Expand a mapped phone and choose **Review arm & restart**, or use **Arm & restart by profile** above the phones. Verify the saved profile, IPs and direct PoE ports before confirming. A single confirmation starts the selected run. Keep the tab open. Active calls will drop on restarted phones. No factory reset is performed.

Choose **Arm only** for a manual reboot. The window starts when you arm, even if the phone last announced itself days ago. Only the next matching MAC and IP can consume that authorization. See [UniFi controls](UNIFI.md) for safety checks and interrupted runs.

## Update

With `:latest`, open the existing Portainer stack, choose **Update the stack**, and enable **Re-pull image and redeploy**. This is a manual update; running containers do not update themselves. A version tag can be used instead for a fixed release.

Keep the same data volume/bind mount and stack name to preserve inventory. Save the old stack and back up stopped application data before upgrades. Updates preserve your Compose settings, including live mode; set `DRY_RUN: "true"` before an update when you want passive startup.

## Controls

- Passive SIP PnP discovery at `224.0.1.75:5060`, SQLite inventory and web GUI.
- Password login, exact Origin checks, CSRF protection and secure session cookies with HTTPS (direct LAN HTTP requires explicit opt-in).
- One confirmed profile assignment applies its MAC symlink; None safely removes that link (v0.3.4+). No config contents are displayed.
- One-shot provisioning windows up to one hour. Unarmed devices receive no replies.
- Optional [UniFi PoE controls](UNIFI.md): GUI site/switch discovery and port selection, connection diagnostics, confirmation, simulation and audit history (v0.3.1+).
- ARM64 Raspberry Pi and amd64 container images; minimal Python dependencies.

Defaults are passive, configuration files are read-only, and PoE writes are disabled. A SIP acknowledgment is not proof that the phone applied configuration; a UniFi acknowledgment is not proof that the phone restarted.

The older file-based installer remains compatible for existing deployments; it is no longer the recommended first-install path. See [operations and recovery](OPERATIONS.md), [publishing](PUBLISH.md), and [verification status](VALIDATION.md).

## Actual file requests in the audit log

Enable the [built-in provisioning server](PROVISIONING.md) in the phone listener to serve existing files and record filenames, resolved targets/profiles, client IPs, HTTP results and byte counts directly in the GUI. It works by IP or behind an ordinary reverse proxy, without shared access logs. A [standalone LAN Compose example](compose.standalone.yaml) is included. [External Caddy log import](FILE_DOWNLOADS.md) remains optional. Server responses do not prove configuration was applied.
