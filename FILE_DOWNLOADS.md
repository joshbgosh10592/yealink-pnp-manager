# Optional external Caddy access-log import

**Recommended for new deployments:** use the [built-in provisioning server](PROVISIONING.md). It records downloads directly and requires none of the Caddy logging setup below. This document remains for installations that keep serving files in Caddy.

Phone Manager can import Caddy access logs and show which provisioning filenames were requested, the client IP, HTTP status and response byte count. Open **Audit log → File requests only**. Use **Refresh audit log** to import newly written records. There is no console command needed for day-to-day use.

This feature needs an image containing `phone_manager/access_log.py`; updating source on GitHub alone does not update the image. Publish a new stable release after CI passes, then update the existing Portainer stack with **Re-pull image** enabled. Preserve the existing `/data` mounts for both services. SQLite tables are added automatically; no migration command is needed.

## One-time Portainer setup

Caddy and Phone Manager must run on the same Docker host for these bind mounts. The host path below is an example: use the SAME dedicated host directory in both stacks. Do not mount Caddy's entire data directory (which contains certificate keys), the Docker socket, or a directory served by Caddy.

1. In the existing **Caddy stack**, add this entry to the Caddy service's existing `volumes:` list:

   ```yaml
   - /srv/phone-manager/access-logs:/var/log/phone-provisioning:rw
   ```

   Keep all existing mounts, networks and ports. The standard root-running Caddy image creates files in the bind directory; Portainer/Docker creates a missing host directory with the short bind syntax. If your Caddy container runs as a custom user, arrange write permission for that user and directory traversal for Phone Manager's UID 10001. The dedicated log files use `0644` so the non-root reader can read them.

2. Inside your **existing provisioning HTTP site block** in the Caddyfile, replace the earlier `log phone_provisioning` block (or its bare `log` directive) with the contents of [deploy/caddy-phone-access.caddy](deploy/caddy-phone-access.caddy). Preserve all existing routing, root and file-server directives. Do not put the logging block outside the site's braces. This file uses only standard Caddy modules.

   ```caddyfile
   log phone_provisioning {
       output file /var/log/phone-provisioning/access.log {
           mode 0644
           roll_size 5MiB
           roll_keep 4
           roll_keep_for 168h
           roll_uncompressed
       }
       format filter {
           wrap json
           fields {
               request>headers delete
               request>tls delete
               resp_headers delete
               user_id delete
               request>uri regexp "[?].*$" ""
           }
       }
   }
   ```

   Update/redeploy the Caddy stack to attach the new volume and load its configuration. Portainer's Caddy container log should show successful startup. If it reports a configuration error, correct that error before proceeding. For later Caddyfile-only edits, validate then reload as usual; changing options on an existing log output file may require a Caddy restart. See [Caddy's logging reference](https://caddyserver.com/docs/caddyfile/directives/log).

3. In the existing **Phone Manager stack**, add under the **phone-manager** service only:

   ```yaml
   environment:
     # Keep existing environment settings here.
     PROVISION_LOG_DIR: "/provision-logs"
   volumes:
     # Keep existing data and config mounts here.
     - /srv/phone-manager/access-logs:/provision-logs:ro
   ```

   These are additions to the existing lists, not a second `environment` or `volumes` key. The listener does not need this mount or setting. No port, DHCP, phone provisioning URL, profile, SIP or PoE behavior changes are required. The importer also works in passive/dry-run mode.

4. Update the Phone Manager stack with the new image and open the GUI. Audit log shows **Connected**, **Waiting for access.log**, or a specific setup/permission status. Explicitly arm your test phone and use your normal provisioning workflow. Refresh the audit log after it boots.

## Reading the results

| GUI result | Meaning |
| --- | --- |
| GET /model.cfg, 200, Served by Caddy | Caddy reported serving that URL; response bytes are shown |
| GET, 206 | Only partial content was served |
| HEAD, 2xx | Headers only; not a downloaded configuration |
| 304 | Not modified; no file body was sent |
| 3xx | Redirect; not proof of a file download |
| 404 | Requested filename was not found |
| 401 / 403 | Access denied |
| 5xx | Server error |

Caddy records **URL filenames**, so a request for `y000000000066.cfg` or a MAC `.cfg` remains that name even when the server follows a symlink to another file. The importer does not read configuration contents, resolve current symlinks to guess historical targets, or label a current profile as the profile historically served. Profile and Attempt are intentionally blank on HTTP rows. Existing SIP events continue to show their recorded profile and attempt ID.

Client IP is taken from Caddy's direct `remote_ip`; forwarded headers are not trusted. The optional device MAC is an **unverified IP match** only when exactly one inventory device has that IP and its latest discovery is within five minutes of the request. Old records, changed IPs, ambiguous matches and requests from other clients may have no MAC; the client IP still appears. The filename itself is not proof of who requested it.

An HTTP success is evidence of the server response, **not** proof that the phone received all bytes, accepted the configuration, or successfully signed in to Teams. No HTTP row changes a provisioning attempt's SIP state or authorizes a response/restart.

## Import behavior and limits

- Import runs on authenticated dashboard loads/refreshes, not continuously in a background service. Caddy continues to log while no one is signed in. Revisit before the retained logs expire if you need a complete history.
- Records are imported from `access.log` and uncompressed timestamped `access-*.log` rotations. Keep the documented naming and `roll_uncompressed`. Compressed logs are not imported.
- Each refresh reads at most 2 MiB / 2,000 records, with a maximum of 32 log files. If a batch remains, the GUI asks you to refresh again. Partial final lines are retried; oversized lines are discarded safely. Symlink/non-regular log files are not read.
- Offsets persist in SQLite; a digest prevents duplicate records after a restart, rename, truncation or re-reading a copied log. Import records and offsets commit together. Imported history stays in SQLite after Caddy rotates/deletes its logs.
- Only the `http.log.access.phone_provisioning` logger, the host/path configured in `PROVISION_URL`, GET/HEAD requests, and `.cfg`, `.boot`, `.xml` filenames are accepted. Firmware images and unrelated traffic are excluded. Keep the default JSON numeric timestamp format.
- Only timestamp, client IP, method, sanitized URL path, status and byte count are retained. Headers, query strings, credentials and response bodies are never stored by the importer or rendered in the GUI. The supplied Caddy filter also removes headers and queries before writing the dedicated log.
- Requests that occurred before file logging was connected cannot be reconstructed from SIP acknowledgments. Previously rotated-away records cannot be recovered by this feature.
- Set `PROVISION_LOG_DIR: ""` to stop importing. Already imported audit history remains visible.

Hardware validation is still required on the deployed Pi/Caddy/phone combination; automated tests cover parser behavior, permission/missing-file statuses, rotation, duplicate prevention, concurrency, partial writes, privacy and GUI authentication. CI additionally exercises the supplied Caddy configuration against a real Caddy container and imports its access log as UID 10001.
