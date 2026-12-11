
# Security

This document describes the security measures built into the redcap-docker container and provides guidance for hardening production deployments.

---

- [Security](#security)
  - [Built-in hardening (defaults)](#built-in-hardening-defaults)
  - [Request guard / CVE-2026-90817](#request-guard--cve-2026-90817)
  - [Read-only webroot and Easy Upgrade](#read-only-webroot-and-easy-upgrade)
  - [File integrity verification](#file-integrity-verification)
  - [HTTP security headers](#http-security-headers)
  - [PHP hardening](#php-hardening)
  - [Docker Secrets — avoiding plaintext passwords](#docker-secrets--avoiding-plaintext-passwords)
  - [Container capabilities](#container-capabilities)
  - [TLS / HTTPS](#tls--https)
  - [REDCap edocs outside the webroot](#redcap-edocs-outside-the-webroot)
  - [Database security](#database-security)
  - [Startup security warnings](#startup-security-warnings)
  - [Reporting vulnerabilities](#reporting-vulnerabilities)

---

## Built-in hardening (defaults)

The following security controls are active **by default** without any configuration:

| Control | Default | Notes |
|---|---|---|
| Read-only webroot | **on** | `www-data` cannot write PHP files into the webroot |
| Apache version hiding | **on** | `ServerTokens Prod`, `ServerSignature Off` |
| HTTP security headers | **on** | `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy` |
| PHP version hiding | **on** | `expose_php = Off` |
| PHP error display | **off** | `display_errors = Off` — errors go to logs, not to the browser |
| Easy Upgrade | **disabled** | `REDCAP_EASY_UPGRADE_ENABLE=false` |
| Request guard (CVE-2026-90817 virtual patch) | **on** | `REDCAP_REQUEST_GUARD=true` — see [below](#request-guard--cve-2026-90817) |
| Web UI module installer | **disabled** | `REDCAP_MODULES_WEB_INSTALL_ENABLE=false` |
| No HTTP access to `temp/` and the default `edocs/`, no PHP execution in `temp/` | **on** | `30-writable-dirs.conf`, see [edocs outside the webroot](#redcap-edocs-outside-the-webroot) |

---

## Request guard / CVE-2026-90817

> [!CAUTION]
> **CVE-2026-90817** is an unauthenticated remote code execution in REDCap itself (CVSS 9.8, actively
> exploited, CISA KEV since 2026-11-18). Anyone with a **public survey link** can run code on the server.
> Affected: REDCap **13.3.0 and later**. Fixed in **16.0.49** (LTS), **17.3.10** (LTS) and **17.4.4** (Standard).
> Other versions in that range have no published fix, so treat them as affected.
>
> **Upgrade REDCap.** The guard below only buys time:
> ```bash
> docker compose exec redcap redcap-upgrade --version 16.0.49   # or 17.3.10 / 17.4.4
> ```

The image ships a small PHP request guard (`/opt/redcap-docker/assets/php/request_guard.php`, loaded via
`auto_prepend_file`) that runs before REDCap on every web request and blocks the known exploit path:

| Rule | Blocks |
|---|---|
| `__passthru` / `route` must be plain strings with no `%` after PHP's own URL decoding | The double-encoded `%2569ndex.php` trick that skips REDCap's route allow-list |
| A passthrough to `index.php` is only allowed with `PdfController:index` or `SendItController:download` | Reaching any other controller (e.g. Data Import) from a survey link |
| Survey requests may not contain PHP stream wrappers (`php://`, `phar://`, `data:`, …) in GET/POST/cookie values | The file-path/stream half of the exploit chain |

Blocked requests get **HTTP 403** and a log line in the container output:

```
[redcap-docker request-guard] BLOCKED (CVE-2026-90817: encoded __passthru/route) GET /surveys/?s=...&__passthru=%2569ndex.php&route=... from 203.0.113.7
```

Search your logs for that string. It shows exploitation attempts. On older logs (before this image),
look for `__passthru=%25` or `__passthru=` together with `route=` other than `PdfController:index` /
`SendItController:download` in access logs.

The container also prints a `[SECURITY]` warning at boot when the installed REDCap version is affected.

Disable the guard only to rule it out when debugging a false positive: `REDCAP_REQUEST_GUARD=false`.
If you set your own `auto_prepend_file` in a custom PHP ini, it replaces the guard. `require` the guard
from your own prepend file to keep it.

---

## Read-only webroot and Easy Upgrade

### What is REDCap Easy Upgrade?

REDCap ships a browser-based upgrade tool ("Easy Upgrade") that lets administrators upgrade REDCap by clicking a button in the admin panel. It works by having the web process write new PHP files directly into the webroot.

### Why is it disabled by default?

> *"Using Easy Upgrade on a production server is no longer recommended because of security implications. Easy Upgrade requires that the REDCap application be able to write files to the main "redcap" directory on the web server, which is not a recommended security practice for production environments because it can make your server vulnerable to certain attacks."*
> — REDCap Consortium

When the webserver process can write PHP files to the webroot, any PHP-level file-write vulnerability (injection, deserialization, path traversal) can be turned into persistent remote code execution by planting a backdoor.

### Default behaviour (production-safe)

With `REDCAP_EASY_UPGRADE_ENABLE=false` (the default), the container sets the following permissions at startup:

```
/var/www/html/           → root:www-data  750 dirs / 640 files
/var/www/html/temp/      → www-data:www-data  750  (REDCap requires write access here)
/var/www/html/edocs/     → www-data:www-data  750  (user upload storage)
```

Apache can serve all files, but `www-data` cannot create or modify PHP files in the webroot.

### The container's own upgrader is unaffected

The `redcap-upgrade` command and `REDCAP_AUTO_UPGRADE=true` run **before Apache starts**, as root, and do not require `REDCAP_EASY_UPGRADE_ENABLE=true`. You can use the full automated upgrade pipeline with the webroot locked down.

### Enabling Easy Upgrade (not recommended for production)

If you specifically need the REDCap browser-based upgrade tool:

```yaml
environment:
  REDCAP_EASY_UPGRADE_ENABLE: "true"
```

The container will print a warning at startup and grant `www-data` write access to the entire webroot. After the upgrade completes, set this back to `false` and restart.

### Installing external modules in the web UI

With the read-only webroot, REDCap's Control Center cannot install external modules: *View modules available in the REDCap Repo → Download* fails with the misleading message *"A duplicate request was detected"*, and deleting a module fails as well. The supported way to add modules is [module provisioning](MODULE_PROV.md), which places the files at startup.

If admins on an instance need to install modules in the web UI, enable it without opening the whole webroot:

```yaml
environment:
  REDCAP_MODULES_WEB_INSTALL_ENABLE: "true"
```

The container then makes only `modules/` writable:

```
/var/www/html/           → root:www-data  750 dirs / 640 files
/var/www/html/modules/   → www-data:www-data  (module installer writes here)
/var/www/html/temp/      → www-data:www-data  750
/var/www/html/edocs/     → www-data:www-data  750
```

This is a narrower risk than Easy Upgrade, but a real one: `www-data` can write PHP into `modules/`, and Apache executes it. A file-write vulnerability in REDCap or in a module can then plant code there. Every module an admin installs also runs with full access to REDCap and its data, so the same trust rules as for provisioned modules apply. Enable it only on instances where admins need it, and prefer module provisioning with pinned versions for production.

Modules provisioned at startup are also owned by `www-data` in this mode, so admins can update or delete them in the Control Center. When you set the option back to `false`, the next start returns `modules/` and all modules in it to `root:www-data` read-only. `REDCAP_EASY_UPGRADE_ENABLE=true` already includes this option.

---

## File integrity verification

The container ships a `redcap-integrity-check` command that compares the running REDCap installation against a freshly downloaded canonical copy from the REDCap community portal.

It detects:
- **Modified files** — PHP files that differ from the canonical source (potential injection)
- **Extra files** — PHP files present in the install but absent from the canonical zip (potential backdoors)
- **Extra root-level files** — PHP files in the document root outside any `redcap_v*` directory

### Running manually

```bash
docker compose exec redcap redcap-integrity-check
```

Credentials are read from `REDCAP_COMMUNITY_USER` / `REDCAP_COMMUNITY_PASSWORD` by default. To use a locally pre-downloaded zip instead:

```bash
docker compose exec redcap redcap-integrity-check --zip /var/www/html/redcap14.9.5.zip
```

```
[INTEGRITY] Checking REDCap v14.9.5 at /var/www/html/redcap_v14.9.5
[INTEGRITY] File extensions checked: php
[INTEGRITY] Downloading canonical REDCap v14.9.5...
[INTEGRITY] Canonical files: 4821  |  Installed files: 4821
[INTEGRITY] RESULT: Clean — no unexpected differences found.
```

### Boot-time check

To abort startup if tampering is detected:

```yaml
environment:
  REDCAP_INTEGRITY_CHECK_ON_BOOT: "true"
```

This requires community portal credentials (or `REDCAP_ZIP_PATH`) and adds a download step to every cold start. Disabled by default.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Clean |
| `1` | Tampering detected |
| `2` | Check could not be completed (missing credentials, download failure) |

### All options

```
--version <X.X.X>       Check against this version (default: auto-detect)
--zip <path>            Use a local zip instead of downloading
--community-user        Portal username (or REDCAP_COMMUNITY_USER env var)
--community-password    Portal password (or REDCAP_COMMUNITY_PASSWORD env var)
--extensions <list>     Comma-separated extensions to compare (default: php)
--report-missing        Also report files in canonical but absent from install
--help                  Show full help
```

---

## HTTP security headers

The following headers are set on every response. Each one is sent exactly once: by default the image's value replaces the copy that REDCap or a module sends itself.

| Header | Default | Env var |
|---|---|---|
| `X-Frame-Options` | `SAMEORIGIN`: other domains cannot embed your REDCap in an iframe | `HTTP_HEADER_X_FRAME_OPTIONS` |
| `X-Content-Type-Options` | `nosniff`: prevents MIME-type sniffing | always set |
| `Referrer-Policy` | `strict-origin-when-cross-origin`: limits referer leakage on cross-origin navigations | `HTTP_HEADER_REFERRER_POLICY` |
| `Permissions-Policy` | `geolocation=(), camera=(), microphone=(), payment=()` | `HTTP_HEADER_PERMISSIONS_POLICY` |

Server identification headers (`X-Powered-By`, `Server`) are suppressed.

### Relaxing the headers

Some setups need less strict values, for example a survey embedded in an iframe on a project website, or an external module that uses the camera or the location of the device.

* Set an env var to a different value, or to an empty value to let the image not send that header at all (REDCap or a module may still send its own).
* `HTTP_SECURITY_HEADERS_MODE=fallback` lets REDCap and modules decide: the image's values are only sent where REDCap or a module does not send the header itself (static files, error pages). The default `override` always sends the image's values.

```yaml
environment:
  # allow embedding surveys on the project website
  HTTP_HEADER_X_FRAME_OPTIONS: ""
  # a module needs the camera
  HTTP_HEADER_PERMISSIONS_POLICY: "geolocation=(), microphone=(), payment=()"
```

With an empty `X-Frame-Options`, add a `Content-Security-Policy` with `frame-ancestors` that lists the sites allowed to embed REDCap (see below), otherwise every site can.

**Content-Security-Policy** is intentionally not set by default — REDCap uses inline scripts and dynamic JavaScript evaluation, making a strict CSP impractical without per-deployment tuning. If you need one, add it via the custom vhost include:

```apache
# /config/apache/custom.virtualhost
Header always set Content-Security-Policy "default-src 'self'; ..."
```

---

## PHP hardening

`91_security.ini` applies these settings unconditionally:

```ini
expose_php = Off        # removes X-Powered-By: PHP/x.x.x from responses
display_errors = Off    # error details go to logs, not to end users
log_errors = On
```

To add further restrictions (e.g. `disable_functions`) mount a custom ini:

```yaml
volumes:
  - ./my-php.ini:/config/php/custom_inis/99-custom.ini
```

> [!CAUTION]
> REDCap uses `exec()` internally (e.g. for PDF generation via Ghostscript). Disabling it will break PDF exports. Test thoroughly before adding function restrictions.

---

## Docker Secrets — avoiding plaintext passwords

Environment variables set in the compose file are visible via `docker inspect` and stored in plain text in the compose file. For production deployments, use file-backed secrets instead.

File-backed secrets keep the values out of `docker inspect` and the compose file. Inside the container they are still exported as environment variables at startup, because REDCap reads its database credentials via `getenv()`.

The container supports `_FILE` variants for sensitive variables. Set the variable to a path, and the container reads the secret from the file at startup:

| Variable | File variant |
|---|---|
| `DB_PASSWORD` | `DB_PASSWORD_FILE` |
| `DB_SALT` | `DB_SALT_FILE` |
| `DB_USERNAME` | `DB_USERNAME_FILE` |
| `REDCAP_COMMUNITY_PASSWORD` | `REDCAP_COMMUNITY_PASSWORD_FILE` |

### Example with Docker Secrets

```yaml
services:
  redcap:
    image: dzdde/redcap-docker
    environment:
      DB_PASSWORD_FILE: /run/secrets/db_password
      DB_SALT_FILE: /run/secrets/db_salt
    secrets:
      - db_password
      - db_salt

secrets:
  db_password:
    file: ./secrets/db_password.txt
  db_salt:
    file: ./secrets/db_salt.txt
```

---

## Container capabilities

The example compose files use a minimal Linux capability set. For your own deployments:

```yaml
security_opt:
  - no-new-privileges:true
cap_drop:
  - ALL
cap_add:
  - CHOWN          # startup uid/gid remapping and permission fixing
  - DAC_OVERRIDE   # file operations during startup
  - SETUID         # Apache drops from root to www-data
  - SETGID         # Apache drops from root to www-data
  - NET_BIND_SERVICE  # bind port 80 inside the container
```

Remove `NET_BIND_SERVICE` if you map Apache to a non-privileged host port (e.g. `"8080:80"`).

The container's own startup scripts set the mode on files *before* handing them to `www-data`, so they work with this minimal set. If you add custom startup scripts that `chmod` a file *after* `chown`-ing it away from root, also add `FOWNER` — changing the mode of a file root no longer owns requires it (`DAC_OVERRIDE` does not cover this).

---

## TLS / HTTPS

The container speaks plain HTTP. TLS should be terminated by a reverse proxy (nginx, Traefik, Caddy, HAProxy) in front of the container. A plain HTTP deployment is only appropriate for `localhost` development.

Configure the public URL in REDCap:

```yaml
environment:
  RCCONF_redcap_base_url: "https://redcap.example.com"
```

The container will warn at startup if `RCCONF_redcap_base_url` uses `http://` and `SERVER_NAME` is not `localhost`.

---

## REDCap edocs outside the webroot

By default REDCap stores user-uploaded files in `/var/www/html/edocs`, inside the webroot. The image denies all HTTP access to that directory and to `/var/www/html/temp`, but a directory outside the webroot is still the safer place, because it does not depend on the Apache configuration.

Move them outside the webroot:

```yaml
environment:
  RCCONF_edoc_path: /data
volumes:
  - ./data/user-files:/data
```

See the [custom edocs example](examples/local_instance_custom_edocs).

---

## Database security

- Use a strong, unique `DB_SALT` (at least 64 random hex characters). Do not reuse the example value.
- Use a dedicated database user with access only to the REDCap database — do not use the MySQL `root` account for the application.
- Enable SSL for the database connection using the `DB_SSL_*` environment variables if MySQL is not on the same host/network as the container.

---

## Data export

The optional periodic data export ([DATA_EXPORT.md](DATA_EXPORT.md)) writes full copies of project data to disk and manages a REDCap service user with export rights:

- Export files are written with mode `640` (directories `750`), owned by `www-data`. Restrict access to the mounted export directory on the host and set `keep` so exports do not pile up.
- The service user (`EXPORT_SERVICE_USERNAME`) gets API export and full data set export rights on every instrument of the exported projects, and no other rights. It has no password. With LDAP, Shibboleth or OpenID Connect, pick a username that can not exist in your directory.
- Suspending the service user in the Control Center stops all exports.
- Point `EXPORT_API_URL` to the internal address of the web container, or use `https://` with `EXPORT_API_VERIFY_TLS=true`.

---

## Project provisioning

The optional project provisioning ([PROJECT_PROV.md](PROJECT_PROV.md)) imports REDCap project XML files on boot:

- A project XML can contain alerts and automated survey invitations that send emails, and records with research data. Only provision XML from trusted sources.
- Only `https://` URLs are downloaded. Pin them with `sha256` so a replaced file is not imported.
- The import runs as `www-data`, so files from the XML end up owned by the web server user like regular uploads. Provisioned projects get no API token.

---

## Startup security warnings

The container prints advisory messages at startup for common misconfigurations:

| Condition | Warning |
|---|---|
| `REDCAP_EASY_UPGRADE_ENABLE=true` | Webroot is writable — not recommended for production |
| `REDCAP_MODULES_WEB_INSTALL_ENABLE=true` | `modules/` is writable, so `www-data` can write PHP that Apache executes |
| `REDCAP_COMMUNITY_PASSWORD` set as env var | Suggests using `_FILE` variant instead |
| `SERVER_NAME=localhost` | TLS not configured |
| `RCCONF_redcap_base_url` uses `http://` (non-localhost) | Unencrypted transport |
| Installed REDCap version affected by CVE-2026-90817 | Upgrade target versions + whether the request guard is on |

---

## Reporting vulnerabilities

Please report security issues in this container (not in REDCap itself) by [opening a GitHub issue](https://github.com/DZD-eV-Diabetes-Research/redcap-docker/issues) or contacting the maintainer directly.

For vulnerabilities in REDCap itself, follow the [REDCap Consortium's disclosure process](https://www.project-redcap.org/).
