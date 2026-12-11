# Yealink PnP Manager

A small, self-hosted inventory and provisioning assistant for Yealink phones, including optional confirmed UniFi PoE restarts. Works alongside your existing provisioning server and Microsoft Teams SIP Gateway; it is not a PBX.

## Deploy with Portainer

1. Copy [compose.yaml](compose.yaml) into **Stacks → Add stack → Web editor**.
2. Edit the addresses, existing configuration directory, profiles and administrator password directly in that file.
3. Deploy. Docker pulls the image and creates the persistent data volume. The app initializes its database and login automatically.

**No clone, installer, `.env`, profiles file, credentials file, or migration script is required.** UniFi's API key and mappings can also be entered directly in Compose. See [COMPOSE.md](COMPOSE.md) for the settings and conversion of an existing install.

The Compose-native configuration requires the new **v0.3.0 or later** image. Publish that release from main and wait for its ARM64/amd64 build before deploying this template. Older images do not support these settings. The release workflow now publishes both the explicit version and `latest`; `latest` is not created by merely pushing source to main.

You still need your existing external voice macvlan and Caddy bridge, approved phone configuration files and a Caddy HTTPS management route. Those are existing infrastructure, just as they are for other applications behind Caddy. Nothing changes DHCP, VLANs, the provisioning URL, or existing model/MAC symlinks during setup.

## Update

With `:latest`, open the existing Portainer stack, choose **Update the stack**, and enable **Re-pull image and redeploy**. This is a manual update; running containers do not update themselves. A version tag can be used instead for a fixed release.

Keep the same data volume/bind mount and stack name to preserve inventory. Save the old stack and back up stopped application data before upgrades. Updates preserve your Compose settings, including live mode; set `DRY_RUN: "true"` before an update when you want passive startup.

## Controls

- Passive SIP PnP discovery at `224.0.1.75:5060`, SQLite inventory and web GUI.
- Password login, exact Origin checks, CSRF protection and secure session cookies.
- One confirmed profile assignment applies its MAC symlink; None safely removes that link (v0.3.4+). No config contents are displayed.
- One-shot provisioning windows up to one hour. Unarmed devices receive no replies.
- Optional [UniFi PoE controls](UNIFI.md): GUI site/switch discovery and port selection, connection diagnostics, confirmation, simulation and audit history (v0.3.1+).
- ARM64 Raspberry Pi and amd64 container images; minimal Python dependencies.

Defaults are passive, configuration files are read-only, and PoE writes are disabled. A SIP acknowledgment is not proof that the phone applied configuration; a UniFi acknowledgment is not proof that the phone restarted.

The older file-based installer remains compatible for existing deployments; it is no longer the recommended first-install path. See [operations and recovery](OPERATIONS.md), [publishing](PUBLISH.md), and [verification status](VALIDATION.md).

## Actual file requests in the audit log

Enable the [built-in provisioning server](PROVISIONING.md) in the phone listener to serve existing files and record filenames, resolved targets/profiles, client IPs, HTTP results and byte counts directly in the GUI. It works by IP or behind an ordinary reverse proxy, without shared access logs. A [standalone LAN Compose example](compose.standalone.yaml) is included. [External Caddy log import](FILE_DOWNLOADS.md) remains optional. Server responses do not prove configuration was applied.
