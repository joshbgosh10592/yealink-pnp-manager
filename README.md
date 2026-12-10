# Yealink PnP Manager

A small, self-hosted inventory and provisioning assistant for Yealink phones. It complements an existing provisioning server and Microsoft Teams SIP Gateway; it is not a PBX.

**Safe by default:** discovery only, read-only phone configurations, no automatic replies, no DHCP changes, and no automatic reboot. A live provisioning attempt requires explicit, expiring authorization for a particular MAC and IP. SIP acknowledgment is not proof that the configuration was applied.

## Get started

After this repository and its `v0.2.0` image are published, run this **single command on your Pi**:

```sh
git clone --branch v0.2.0 --depth 1 https://github.com/joshbgosh10592/yealink-pnp-manager.git && sudo python3 yealink-pnp-manager/tools/install.py
```

The guided setup downloads the prebuilt image, asks for your existing site settings, prepares private local storage, and starts the manager in passive mode. No Python packages need to be installed on the host. It can back up and add the management site to an existing, bind-mounted Caddyfile, validate it, and restore the original if validation fails. It never moves or rewrites your phone configuration files or model/MAC symlinks.

You need a Linux ARM64 Pi (or amd64 host), Docker with Compose v2.20+, Git, Python 3.9+, the existing voice macvlan, and an existing Caddy container on a user-defined bridge. You'll supply the provisioning URL, profile filenames, management hostname and allowed administrator subnet. DNS and trusting Caddy's internal certificate authority remain site-specific one-time steps.

**Prefer Portainer to own the stack?** Add `--prepare-only` to the install command. Then paste `/opt/yealink-pnp-manager/portainer-stack.json` into Portainer's stack editor and deploy. The default command uses Docker Compose: its containers are visible in Portainer, but its stack remains externally managed. Choose one owner; do not deploy it twice.

## Update later

For a command-line-owned installation, once the next release exists:

```sh
sudo python3 /opt/yealink-pnp-manager/manager.py update v0.2.1
```

The updater pulls the release, pins its image digest, backs up the stopped database, and restarts **in passive mode**. There is no unattended updating or floating `latest` tag. Portainer-owned stacks are updated through Portainer instead; the script refuses to create a competing stack.

## What's included

- Passive SIP PnP discovery at `224.0.1.75:5060`, SQLite inventory and a small web GUI.
- Password login, CSRF protection, secure cookies and restricted HTTPS management through existing Caddy.
- Approved profiles and explicit, guarded MAC-symlink changes; no config editor or config-content display.
- One-shot provisioning with expiry, cancellation, transaction-matched acknowledgment and audit history.
- GitHub Actions tests and ARM64/amd64 images in GitHub Container Registry.
- Guided first installation, existing-manager state reuse, and a backup-before-update command.

Site addresses and credentials are supplied locally. Public tests use documentation IP ranges and a synthetic device. Actual `.cfg` files, credentials, database, Caddy backups and generated deployment settings belong outside this repository.

See [publishing](PUBLISH.md), [installation details and recovery](OPERATIONS.md), and [test results and limitations](VALIDATION.md).

## Optional UniFi PoE restart

[UniFi setup and Portainer instructions](UNIFI.md) cover API-key storage, certificate trust, approved phone-to-port mappings, simulation and explicit one-shot power cycling. Disabled by default; there are no automatic reboots.
