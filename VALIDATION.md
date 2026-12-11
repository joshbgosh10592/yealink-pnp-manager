# Verification status

## Application and installation tests

**92 tests passed** locally on Python 3.12.14 with the shipped dependency pins. This includes the original application safety/authentication tests plus new installation tests for generated passive manifests, separate networks, credential compatibility and permissions, approved paths/URLs, Caddy append/idempotency, Caddy rollback on failed validation, and failed-update database snapshots. Installer-summary tests verify URL normalization, complete non-secret output and read-only inspection of legacy settings. Password-prompt tests cover retries, length boundaries, cancellation and no password echo. Runtime tests also verify that local address/URL settings are required and are used in generated SIP packets.

Tests substitute Docker/Caddy calls; they do not contact real phones or modify the live Pi. The Caddy rollback test verifies restoration of an isolated fixture file, not the production Caddy instance.

## Publication hygiene

The public package uses documentation IP ranges and a synthetic test MAC. The original site's IPs, MAC and provisioning domain were removed. The public GitHub owner/repository address was included intentionally. No actual phone config, database, generated deployment settings, credentials, private keys, backups or bytecode are included in the ZIP.

The included hygiene check passed, and a targeted scan found none of the original site's identifiers. Test strings named `SECRET-CONFIG-PASSWORD` and `PRIVATE-PHONE-CONFIG` are invented fixtures used to prove that the app does not render config contents.

The checker is not a comprehensive secret scanner. Future contributions still require staged-diff review and the repository's security tooling. This is source prepared for publication, not a claim of independent security certification.

## Deployment files and dependencies

The GitHub workflow and Dependabot files parsed as YAML. `pip check` found no broken requirements. Generated deployment files are JSON (valid YAML) and are structurally tested for passive mode, read-only configuration mounts, external networks and no published ports.

The v0.2.0 GitHub test/image workflow passed, and its public image manifest includes ARM64 and amd64. The user has reported preparing and deploying the Portainer stack. Live Pi/Caddy access is unavailable in this development workspace; deployment health and phone behavior have not been independently verified. The login fix described below is in current source, not retroactively in the immutable v0.2.0 image.

## Real-browser login regression

An isolated HTTPS test in Chrome reproduced the original no-referrer policy failure: the browser submitted Origin: null and login returned 403. With the corrected same-origin policy, Chrome submitted the expected origin, login returned 302 and the dashboard loaded. The test used invented credentials and temporary local certificates, with no church network access. Unit tests also confirm that missing, null and foreign origins and missing CSRF tokens remain blocked.

The optional harness is `python -m tests.browser_login` (requires Node, Playwright, Chromium and OpenSSL; see --help for executable paths). It intentionally tests both the failing old policy and the fixed policy. It is not part of the default unit-test CI job. Existing v0.2.0 installs can use the documented Caddy response-header override before upgrading their application image.

The extended-window tests cover a discovery near the end of a one-hour window, duplicate suppression, expiry without replies, accepted durations and rejection of unbounded values. The authenticated GUI workflow also submits the one-hour duration. These changes have not been tested on the live Pi.

## Runtime limitations

The application retains the earlier tested SIP 200 OK → 200 ms pause → NOTIFY exchange. The deployment settings now supply the exact local address, subnet and existing URL; multicast remains `224.0.1.75:5060`. The daemon's strict parsing/ACK matching and these installation changes remain untested with a real phone. Other models/firmware may need adaptation.

One-shot handling is at-most-once at application level, not guaranteed UDP delivery. Restarts consume unfinished attempts. SIP acknowledgments are matched to the transaction but do not prove a download or applied configuration. Independent phone/Teams validation is required.

The installer supports a standard writable bind-mounted `/etc/caddy/Caddyfile` and an existing user-defined bridge. Other Caddy deployments get a manual snippet. DNS records and internal-CA trust are not automated. Existing config directory access/absolute symlink layouts may require a one-time administrator adjustment; the installer stops instead of rewriting those files.

## Reproduce checks

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -v
.venv/bin/python tools/check_public.py
.venv/bin/pip check
```

After publishing, verify the first image build, run setup in passive mode, confirm no SIP replies or config writes, then explicitly authorize only the intended test device. Preserve a private backup of existing Caddy/configuration before the first live operation.

## UniFi controls

Optional confirmed PoE power cycling is checked against the official Network 11.1.61 schema. The 13 new tests use simulated transport and cover one-use/concurrent confirmation, CSRF, TLS/redirect policy, dry-run gates, mismatched topology, expiry, settings changes, cooldown, durable claims, indeterminate failures and inventory pagination. Live UDM-Pro behavior remains unverified. See UNIFI.md for setup and exact-port mapping limitations.

## Compose-native configuration

Six additional local tests cover first-start authentication, credential changes/session rotation, private hash storage, file compatibility, environment profile mappings, UniFi configuration, direct API-key use and inline CA trust. The GitHub workflow additionally validates compose.yaml and runs a built-image non-root/shared-volume smoke check. Real Raspberry Pi/Portainer deployment remains unverified from this workspace.

## UniFi discovery GUI and diagnostics

Twelve additional tests verify site/switch/port discovery, single-site selection, multiple sites, persisted controller-scoped mappings, Compose precedence, stale/invalid selections, duplicate ports, mapping-change invalidation, authenticated/CSRF-protected saves and separate power confirmation. Transport tests distinguish HTTP authorization errors, TLS name/trust/expiration errors, malformed CA, DNS failure, refusal and timeout without exposing secret fixture text or remote response contents. No live controller connection has been verified; the older generic inventory failure alone cannot establish its cause.

## Optional UniFi TLS verification

Three additional tests verify explicit opt-out uses a per-client TLS context, keeps HTTPS, ignores optional CA inputs only when disabled, and leaves global/default verification enabled. Invalid flags are rejected; a TLS policy change changes the configuration revision and invalidates prior PoE previews. This option has not yet been tested against the live UDM.

## Home-page assigned port

Three new tests cover saved switch-name persistence, dashboard rendering without API access, older mapping name refresh without changing its version, Compose mapping precedence, and controller scoping. User screenshots demonstrate successful live switch/PoE-port discovery; actual physical power cycling and configuration application are still not independently verified.

## Combined profile assignment

Ten additional tests cover confirmed profile/link updates, None removal, model/profile-file preservation, idempotent existing links, active-attempt and stale-page rejection, passive-mode immutability, safe refusal of regular/broken/external/paused targets, cleanup after rename failures, and fixed permission/read-only/full-storage errors without inventory changes or sensitive details. The live host filesystem permissions have not been independently inspected; a writable Docker bind alone does not establish directory write access.

## Caddy file-request audit

Automated coverage includes HTTP results, query/header/body exclusion, bounded imports, partial writes, rotation/copy/truncation deduplication, persistent cursors, concurrent readers, inaccessible files, symlink rejection, stale IP matching and authenticated GUI filtering. `tests/caddy_access_smoke.py` runs in CI with a real Caddy container and imports 200/404/HEAD/302/304 responses through a read-only volume as UID 10001. Actual Pi, LAN attribution and phone application remain deployment checks.

## Built-in provisioning

Read-only file serving is tested for direct IP and trusted-proxy clients, forwarding-header spoof protection, root confinement and symlink chains, rejected special/oversized files, HEAD/404 handling, audited resolved targets/profiles, content/query/header exclusion, audit-write failure, interrupted responses, schema compatibility, process supervision and explicit standalone HTTP management opt-in. CI also runs the non-root Gunicorn service directly and behind an unmodified Caddy reverse-proxy route. Production ARM64 phone downloads and local-setting application remain unverified until tested at the site.
