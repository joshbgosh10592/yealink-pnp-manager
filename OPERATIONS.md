> For new deployments, use [compose.yaml](compose.yaml) and [COMPOSE.md](COMPOSE.md). The installer/file-based instructions below remain available for existing installations.

# Installation details and recovery

## One-time setup

Run `tools/install.py` on the Linux Docker host, in an interactive terminal with sudo. Default installation files live in `/opt/yealink-pnp-manager`; runtime state defaults to `/portainer/Files/AppData/PhoneManager`. Neither belongs inside the Git checkout.

The wizard:

1. Checks Docker/Compose, detects the existing voice subnet and its reserved single-address range where available, and rejects a voice IP already used by a Docker container. It does not probe non-Docker devices: verify the address is reserved/free independently.
2. Asks for the exact existing provisioning URL, configuration directory, and profile targets. If a prior manager profile map exists, it reuses it. It reads filenames and link metadata, not phone configuration contents.
3. Lists user-defined bridge networks already attached to Caddy and lets you choose one. This avoids modifying/recreating Caddy's stack or network attachments. The web app joins that bridge only; the listener joins the voice macvlan only. Neither publishes ports.
4. Asks for a separate HTTPS management origin and explicit administrator LAN/VPN subnets. Choose internal TLS if you will trust Caddy's CA, or automatic public certificates only if DNS/ACME reachability is already arranged.
5. Shows a concrete plan, then pulls the versioned image and pins its digest. It creates missing local state folders and password credentials, or preserves the existing credentials. An existing manager must be stopped before import; an existing database is backed up before reuse.
6. Runs an isolated, networkless access check as UID 10001. If directory traversal or the existing symlink layout is incompatible with the container mount, setup stops. It does not recursively chmod/chown existing phone files. Have the host administrator grant appropriate directory ACLs or reconcile absolute links. Existing regular/paused/model/MAC configurations remain untouched.
7. Generates `compose.json`, `portainer-stack.json`, a management Caddy snippet, and private installation metadata. JSON is accepted as a Compose YAML document and avoids hand-editing environment substitutions. These generated files contain real local addresses; never commit them.
8. If you chose automatic Caddy integration and its standard Caddyfile is a writable host bind mount, backs it up privately, appends only the new management site, validates and reloads. If validation/reload fails, it restores the original file and attempts to reload it. It never copies Caddy configuration into the public checkout. If automatic integration is unavailable, it leaves a snippet for manual integration.
9. Starts the stack with health checks, or stops at prepared files with `--prepare-only`.

Do not edit Caddy or run another provisioning manager concurrently with setup. Standard Caddyfile path inside the container is `/etc/caddy/Caddyfile`; custom paths, config adapters, Docker labels, named-volume-only configs and API-managed Caddy require manual snippet integration. A preexisting occurrence of the management hostname is rejected rather than overwritten.

Create the management DNS record pointing to Caddy and trust its CA when using internal TLS. The script cannot safely infer or change your DNS provider, router rules or client trust stores. It adds no DHCP option and does not change the existing HTTP provisioning site.

By reusing Caddy's bridge, this MVP shares that bridge with any existing peers. The application still requires login/CSRF; only attach trusted services to the bridge. If you require a dedicated management bridge, first add it persistently to Caddy's own stack, then select it during setup. Do not attach management to the voice network.

## Re-run or resume

Current source installers show every selected non-secret setting before confirmation and after completion: provisioning URL, voice subnet, allowed administrator LAN/VPN CIDRs, profile targets, Caddy settings, image and deployment owner. Both URL prompts accept a trailing slash or no trailing slash. The provisioning directory URL is stored with a final slash; the management origin is stored without one. Existing directory paths and HTTP/HTTPS choices are preserved.

To inspect saved choices without changing files or starting containers, use the updated source checkout:

```sh
sudo python3 ~/yealink-pnp-manager/tools/install.py show
```

This also works with settings from older installers. The saved summary describes initial choices and recorded setup status, not live container health. Older installations did not record the automatic-Caddy integration choice; that field is explicitly marked unknown rather than guessed. Passwords, credential hashes, session keys and configuration contents are never printed.

Once installation metadata exists, rerunning setup will not overwrite it. For a Compose-owned install whose first startup failed, inspect the problem and then:

```sh
sudo python3 /opt/yealink-pnp-manager/manager.py status
sudo python3 /opt/yealink-pnp-manager/manager.py start
```

Before metadata exists, a partially completed setup may have created credentials or appended the managed Caddy block. Rerunning with the same settings reuses those files and recognizes an identical Caddy block. Differing existing profiles or management blocks are rejected, not silently overwritten. Partial image downloads/local backups may remain.

For Portainer-owned installs, use Portainer to start and update. The installation metadata records the chosen owner; the update/start commands refuse to run a competing stack.

## Enable live provisioning deliberately

First verify discovery, profile targets, actual device identity and existing symlinks. All supplied manifests start with `DRY_RUN=true`, read-only `/config`, and `ALLOW_SYMLINK_WRITES=false`.

When ready for an explicitly authorized test, edit the managed stack in its owner's interface:

- Set `DRY_RUN` to the string `false` in **both** services.
- If you need the GUI to change MAC symlinks, set web `ALLOW_SYMLINK_WRITES` to `true`, change only web's `/config` mount to `read_only: false`, and grant UID 10001 write/traverse access to that directory. The listener's config mount remains read-only.
- Redeploy both services. A listener restart disarms prior unfinished attempts.
- Review a single device's MAC/IP and assigned profile, confirm the profile assignment and its link change if needed, then explicitly arm a short one-shot window. No phone reboot is sent.

Never replace an existing regular file or restore a `.cfg.pause` simply to make provisioning proceed. The manager refuses those cases for review. Link changes use atomic rename and application locks, but external editors do not honor those locks; stop concurrent config editing. Configuration file contents are not fingerprinted, so in-place target edits are not detected.

States are `armed`, `claimed`, `notify_sent`, `sip_acknowledged`, `sip_rejected`, `ack_timeout`, `dry_run`, `expired`, `cancelled`, `send_failed`, `interrupted`, or a blocked-change state. A durable claim prevents automatic replay. SIP remains unauthenticated on the voice network and can be spoofed. A matching SIP 2xx proves only acknowledgment—not download, application, Teams registration or calling. Verify those separately on the phone.

Expiring authorization limits the manager's SIP reply. It does not expire Caddy's existing URL or symlinks, nor prevent independent config downloads. Existing profile contents determine the effect on Teams; the manager does not rewrite them or guarantee that Microsoft provisioning preserves custom settings.

## Update and rollback

The command-line updater pulls before stopping anything, stops this manager, backs up its database directory and deployment metadata, and starts the new image **passive**. It preserves the recorded source directories and network configuration. If health checks fail, it attempts to stop the new containers and records `update_failed`; it does not automatically run an old image against a potentially migrated database.

Backups are in `/opt/yealink-pnp-manager/backups`. They are private and may contain inventory and existing Caddy secrets. An update/import database snapshot must have a `backup-complete` marker before you use it for recovery; a disk-full or interrupted copy may leave an incomplete directory. Stop both services before any manual restore. Restore the matching database directory and prior Compose/installation metadata from the selected update snapshot, retaining UID 10001 ownership. Then use the old image digest recorded in that snapshot. Do not mix a restored old image with an unreviewed newer database.

For Portainer updates: stop the stack, privately back up the entire runtime `data` directory (including WAL/SHM), select the new released image/digest in both services, reset passive/read-only flags, and redeploy. Keep previous stack/image details for rollback.

The updater does not prune backups; monitor disk use. Image updates do not update the copied host-side manager script. Follow release notes for script or schema migrations.

## Authentication, storage and removal

### Login rejected before the password is checked (v0.2.0)

The initial image sends `Referrer-Policy: no-referrer`. Chrome can then send `Origin: null` on a normal login form POST, which the app correctly refuses. Current source fixes the response policy to `same-origin`; Origin and CSRF validation remain enforced. The original unit-test client supplied its own Origin header, so it missed this browser behavior.

For the existing v0.2.0 image, a Caddy response-header override fixes the browser behavior without replacing the image. Back up the Caddyfile privately and add this line **inside the management site's block only**, then validate and reload Caddy:

```caddyfile
header >Referrer-Policy same-origin
```

The `>` defers the override until Caddy writes the response, so the app's old header cannot overwrite it. Reload the login page before trying again. Do not remove CSRF validation or accept null/foreign origins. This header fix is separate from certificate trust; it does not make an internal certificate publicly trusted.

For publicly trusted TLS with existing internet-facing Caddy, arrange the management hostname's public DNS to resolve to that Caddy endpoint, then remove `tls internal` from **that management block only**. Retain the LAN/VPN allowlist, authentication and the existing HTTP phone-provisioning site. A publicly trusted certificate does not require making the dashboard accessible to all clients. Keep any internal DNS override pointing to Caddy's LAN address.

If inbound ACME validation cannot reach Caddy, use DNS-based validation configured for your DNS provider instead. Do not assume a DNS provider's hosting certificate is installed on Caddy.

See [Fetch Origin-header behavior](https://fetch.spec.whatwg.org/#append-a-request-origin-header), [Caddy deferred response headers](https://caddyserver.com/docs/caddyfile/directives/header), and [Caddy certificate validation](https://caddyserver.com/docs/automatic-https#acme-challenges).

Username is `admin`; the password is interactively chosen and stored only as a salted PBKDF2 hash. Current source installers accept 8–256 characters and retry short, oversized or mismatched entries without exiting setup. A longer, unique passphrase is recommended, not required. The original v0.2.0 installer/image utility used a 16-character minimum; use the updated host installer for the improved prompts. The session signing key and password hash are in `secrets/auth.json`, mode 0600. Keep the containing directories private. This is one admin account with a 30-minute sliding session and a global login rate limit, not per-user SSO.

No raw SIP packets, credentials or phone config contents are rendered/logged by the app. Audit history is local SQLite and not tamper-evident; history/backups do not automatically expire. Use local disk, not NFS/SMB, for SQLite. Inventory is capped at 2,000 discovered MACs; the UI shows the newest 500 devices. Provisioning, UniFi PoE and audit histories each show 20 rows per page. Show all loads the full matching history for that section and can be slow for large databases.

To stop new responses, stop the listener; packets already sent cannot be withdrawn. Removing the manager does not undo deliberate MAC-link changes or revoke Caddy-hosted files. Restore only intended link changes from your own private config backup. Leave the existing voice network, model profiles, provisioning site and Teams setup intact.

## Assignment and authorization windows

1. Choose a profile, check **Confirm assignment and symlink change**, and select **Assign profile**. In live/write-enabled mode this updates the MAC symlink and inventory together in one action. Choose **None** to remove only the approved MAC symlink and clear the assignment. In simulation mode neither inventory nor links change. The old separate apply step is removed in v0.3.4.
2. Choose 1, 3, 5, 15, or 30 minutes, or 1 hour, then explicitly authorize this device once. The default is 15 minutes.

Longer windows allow more time for the next phone discovery; they never enable repeated provisioning. One attempt consumes the authorization, even if delivery fails. Cancel an unused authorization in Provisioning history. A restart interrupts pending attempts. The existing provisioning URL remains available independently of authorization.

Optional, explicitly confirmed UniFi PoE power cycling is documented in [UNIFI.md](UNIFI.md). These UI/window changes require a new image release; updating the source checkout alone does not update a running Portainer stack.

## Assignment write failures (v0.3.4+)

The GUI reports directory permission failures, a read-only mount, or full storage with fixed, non-sensitive messages and records `assignment_write_failed`. A normal filesystem failure leaves the prior inventory assignment intact. Already-correct approved links are not rewritten.

An intent event (`assignment_change_requested`, or older `symlink_change_requested`) without a completion event does not prove success. Filesystem changes and SQLite cannot form a single atomic transaction: if storage fails after a link changes but before inventory commits, the interface says to refresh and review. Retry only after reviewing the current link. Provisioning still checks that the physical link matches inventory. Stop external config edits during an assignment change.

**None** never deletes profile files, model symlinks, regular MAC files, paused files, or unsafe/unapproved links. It does not undo configuration already applied on a phone. It also leaves the phone's UniFi port mapping intact.

## Reading provisioning history

Each row shows the original authorization duration and elapsed time to the matching SIP discovery, measured from arming. The duration controls how long YPM waits for discovery. It does not limit HTTP downloads.

History uses existing audit records, including older attempts. It matches GETs by source IP for five minutes from notify_sent, ending earlier at the next authorization for that phone or address. Conflicting known MACs are excluded. Matching is approximate because phones share a provisioning URL. No match means no matching evidence was recorded. Model CFG, device MAC CFG and XML requests appear separately. The filenames help identify stale directories. External logs can show a MAC file response without confirming the assigned profile. A completed response cannot confirm application on the phone. See the file request audit for every retry.
