# Verification status

## Application and installation tests

**41 tests passed** locally on Python 3.12.14 with the shipped dependency pins. This includes the original application safety/authentication tests plus new installation tests for generated passive manifests, separate networks, credential compatibility and permissions, approved paths/URLs, Caddy append/idempotency, Caddy rollback on failed validation, and failed-update database snapshots. Installer-summary tests verify URL normalization, complete non-secret output and read-only inspection of legacy settings. Password-prompt tests cover retries, length boundaries, cancellation and no password echo. Runtime tests also verify that local address/URL settings are required and are used in generated SIP packets.

Tests substitute Docker/Caddy calls; they do not contact real phones or modify the live Pi. The Caddy rollback test verifies restoration of an isolated fixture file, not the production Caddy instance.

## Publication hygiene

The public package uses documentation IP ranges and a synthetic test MAC. The original site's IPs, MAC and provisioning domain were removed. The public GitHub owner/repository address was included intentionally. No actual phone config, database, generated deployment settings, credentials, private keys, backups or bytecode are included in the ZIP.

The included hygiene check passed, and a targeted scan found none of the original site's identifiers. Test strings named `SECRET-CONFIG-PASSWORD` and `PRIVATE-PHONE-CONFIG` are invented fixtures used to prove that the app does not render config contents.

The checker is not a comprehensive secret scanner. Future contributions still require staged-diff review and the repository's security tooling. This is source prepared for publication, not a claim of independent security certification.

## Deployment files and dependencies

The GitHub workflow and Dependabot files parsed as YAML. `pip check` found no broken requirements. Generated deployment files are JSON (valid YAML) and are structurally tested for passive mode, read-only configuration mounts, external networks and no published ports.

Docker/Compose and live Caddy are unavailable in this development workspace. The GitHub workflow has not run, the GHCR image has not been built/published, and the installer has not been executed on the Raspberry Pi. Compose semantic validation, multi-platform builds, actual permissions, Caddy validation/reload, health checks and end-to-end installation remain to be verified after publishing.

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
