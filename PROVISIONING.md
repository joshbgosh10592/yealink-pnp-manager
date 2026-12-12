# Built-in provisioning: no Caddy logging dependency

The **phone-listener** container can serve the existing phone files itself and write HTTP events directly to the same SQLite audit log used by the GUI. No extra container, shared access-log directory, Docker socket, external logging service or Caddy-specific integration is required.

Both modes are supported:

- **Direct IP:** phones fetch `http://VOICE_IP:8080/`. No provisioning reverse proxy is required.
- **Reverse proxy:** preserve your existing hostname/URL and proxy it to the listener. Any HTTP reverse proxy can be used; Caddy needs only an ordinary `reverse_proxy` route.

The management GUI remains a separate service, with authentication and CSRF protection. The provisioning HTTP endpoint exposes no management routes and receives no admin password or UniFi API key.

## Standalone LAN deployment

Use [compose.standalone.yaml](compose.standalone.yaml). Set your real voice address/subnet, existing external macvlan network, config directory, profiles, administrator password and the Docker host's LAN address in `PUBLIC_ORIGIN`. Keep an existing installation's current `/data` bind mount for **both** services instead of switching to the example's named volume.

The example:

- Serves provisioning files at `http://192.0.2.5:8080/` on the listener's macvlan IP. There is no host port mapping for this endpoint.
- Publishes management at Docker host TCP 8088; `PUBLIC_ORIGIN` must match the hostname/IP and port used in the browser.
- Uses an ordinary private management bridge, with no dependency on `caddy_default`.
- Explicitly opts into unencrypted LAN HTTP management with `ALLOW_HTTP_MANAGEMENT: "true"`. Use this only on a trusted LAN/VPN; credentials and phone files travel unencrypted. HTTPS management remains the default and is recommended with any TLS reverse proxy.
- Keeps SIP in `DRY_RUN: "true"` and configuration mounts read-only. **HTTP file serving is independently enabled by `PROVISION_HTTP_ENABLED: "true"`** and serves allowed incoming GET/HEAD requests even when SIP is passive. HTTP requests never arm a phone or trigger provisioning/reboots.

To enable real one-shot SIP provisioning, set shared `DRY_RUN: "false"`. To manage profile symlinks, enable `ALLOW_SYMLINK_WRITES` in the web service and give only that service a writable `/config` mount with appropriate host permissions. The listener only needs read access to configs.

## Existing hostname behind a reverse proxy

Keep your current `PROVISION_URL` unchanged. In the shared phone settings, add:

```yaml
PROVISION_HTTP_ENABLED: "true"
PROVISION_HTTP_PORT: "8080"
PROVISION_HTTP_TRUSTED_PROXIES: "caddy"
PROVISION_HTTP_PROXY_ONLY: "true"
```

`caddy` is the proxy's container DNS name on the shared Docker bridge. This also accepts space/comma-separated trusted IPs or CIDRs. For another proxy, use its container name/IP instead. Do not broadly trust all networks. Proxy-only mode resolves names per request. Other modes cache them for 30 seconds. Failed resolution removes that hostname's trusted addresses.

In **phone-listener**, add a temporary writable directory for Gunicorn and attach the existing management bridge as well as its voice macvlan:

```yaml
tmpfs: ["/tmp:size=16m,mode=1777"]
networks:
  management:
    aliases: [yealink-pnp-manager-files]
  voice:
    ipv4_address: *voice-ip
```

Keep its existing image, command, data/config mounts, security settings and voice network definition. No host ports are needed. The listener's default bind address is `0.0.0.0` so it accepts traffic on either network, subject to the client allowlist below.

Replace the provisioning site's `root`, `file_server`, and special logging configuration with an ordinary proxy route. For Caddy:

```caddyfile
http://provisioning.example.invalid {
    @unauthorized not remote_ip 192.0.2.0/24
    respond @unauthorized "403 Forbidden - Unauthorized Network" 403
    reverse_proxy yealink-pnp-manager-files:8080
}
```

Replace the hostname and voice subnet with your own. In proxy-only mode (v0.3.8+), set the provisioning client allowlist only on the proxy. Keep administrator networks on the separate management site. Remove PROVISION_HTTP_ALLOWED_CIDRS from Compose. VOICE_CIDR remains required for SIP discovery. The listener rejects direct HTTP clients, including clients on the voice VLAN. Configure only a trusted proxy hostname or individual IP, and restrict every proxy route to this upstream. Requests blocked by the proxy never reach the listener audit. This example assumes clients connect directly to Caddy. Preserve any additional access rules your site needs, and leave unrelated sites and the management proxy alone. Other proxies should preserve the request path and **overwrite or append the real connecting client IP** in `X-Forwarded-For`. The server uses the last IP in that header only when the direct peer matches `PROVISION_HTTP_TRUSTED_PROXIES`. Caddy's normal reverse proxy supplies this header without custom logging configuration.

Remove `PROVISION_LOG_DIR` (or set it to `""`) and remove the `/provision-logs` mount from **phone-manager**. The dedicated Caddy log mount can also be removed if nothing else uses it. Previously imported audit records remain in SQLite.

Update the Phone Manager stack with the new image first, then change/reload the proxy route. The existing `http://HOST/` provisioning URL, XML directory URLs, Teams gateway settings and model/MAC symlinks stay valid. Direct `http://VOICE_IP:8080/` access requires proxy-only mode to be disabled. In that case, this does not change the hostname advertised in SIP NOTIFY. If your `PROVISION_URL` uses a path prefix, include that prefix on direct requests as well.

## Compose settings

| Setting | Default / meaning |
| --- | --- |
| `PROVISION_HTTP_ENABLED` | `false`; explicitly enable serving files in the listener |
| `PROVISION_HTTP_BIND` | `0.0.0.0`; optionally bind only a specific container IPv4 address |
| `PROVISION_HTTP_PORT` | `8080`; unprivileged port 1024–65535 |
| `PROVISION_HTTP_PROXY_ONLY` | Default `false`. Set `true` to accept only trusted proxy peers with a valid forwarded address and delegate client policy to them |
| `PROVISION_HTTP_ALLOWED_CIDRS` | Defaults to `VOICE_CIDR`; space/comma-separated client subnets allowed to fetch files |
| `PROVISION_HTTP_TRUSTED_PROXIES` | Empty; proxy peer names/IPs/CIDRs allowed to supply the real client IP |
| `PROVISION_URL` | Exact URL advertised in SIP; use the hostname or direct listener IP and port, ending in `/` |
| `ALLOW_HTTP_MANAGEMENT` | `false`; explicit opt-in for direct unencrypted LAN management |
| `PUBLIC_ORIGIN` | Exact browser origin for GUI/CSRF checks; HTTPS normally, or HTTP with the opt-in above |

With proxy-only mode disabled, client subnet checks apply **after** trusted-proxy IP extraction. This means an internet request relayed through a trusted proxy is still rejected if its client IP is not in an allowed subnet. Direct clients cannot bypass the allowlist by forging forwarded headers. NAT may hide a phone's original IP; adjust routing or the allowlist deliberately, and expect IP attribution to reflect what the server actually sees.

Management HTTP opt-in retains login, CSRF/origin checks, HttpOnly and SameSite cookies. HTTPS uses the existing secure `__Host-` cookie; direct HTTP uses a separate LAN session cookie. Switching schemes requires signing in again. Do not expose unencrypted management to the internet.

## Audit behavior

Open **Audit log → File requests only** and refresh. The built-in server writes events immediately; the dashboard refresh only displays them. Rows show:

- Actor `listener_http`, request path, client IP and HTTP status.
- The resolved file actually opened, even through model/MAC symlink chains.
- The approved profile matching that resolved file, when unique. It may differ from the device's inventory assignment (for example, a model file matching Base).
- Response byte count and `Served by listener`, `Headers only`, `Transfer interrupted`, or `Response started; completion unknown`.

A durable audit intent is written before any configuration bytes are returned. If that write fails, the request returns 503 without sending configuration contents. Completion is recorded only after the application response iterator finishes. A process kill may leave a pending record; neither that nor a disconnected stream is labelled completed. Byte counts measure bytes handed to the HTTP server, not proof of receipt or application on the phone. There is no claim of Teams sign-in success.

The optional device MAC is still an unverified match against a unique, recent discovery at that IP. HTTP events do not change SIP attempt states, infer a SIP attempt ID, or trigger actions. Existing optional Caddy-log import remains supported for users whose files are still served externally; it is not needed in built-in mode.

## Serving limits and validation

- Read-only GET/HEAD service for `.cfg`, `.boot` and `.xml`; no directory listings, writes, firmware images or management endpoints.
- Relative URL paths and symlink targets must remain inside `/config`. Traversal, escaping links, hidden URL paths and special files are rejected. Files are limited to 8 MiB.
- The file is opened through confined, no-follow directory descriptors after resolving approved in-root symlinks, then read as a bounded snapshot. Existing model links and profile files are never modified by this server.
- Requests receive full responses with `Cache-Control: no-store`; Range and conditional-cache headers do not produce partial/304 responses. Phone-side caching and local-setting protection can still affect application.
- Configuration contents, query strings, authorization headers and cookies are never written to audit records or access logs. The endpoint necessarily sends the configuration contents to an allowed requesting phone.
- HTTP is supervised by the listener using the already-installed Gunicorn; if the HTTP child exits, the listener exits so Docker's restart policy restarts the container. Configure the listener's `/tmp` tmpfs when enabling it.
- The safe default is disabled; the standalone example explicitly enables HTTP while leaving SIP passive. No DHCP, Teams, PBX, automatic response to unarmed SIP devices, or automatic reboot changes are made.

Unit tests cover direct/proxy access, spoofed headers, file confinement, symlink chains, byte counts, secret exclusion, audit failure and interrupted transfers. CI checks the real non-root container with direct HTTP and a normal Caddy reverse proxy. The deployed ARM64 Pi/phone/network combination still needs a test before broader use.
