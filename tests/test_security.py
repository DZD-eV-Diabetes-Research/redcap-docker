# Security integration tests for redcap-docker.
#
# All tests use the session-scoped installed_a_snapshot fixture (fast path,
# ~30s per test) — no extra downloads are performed beyond the two that the
# full suite already downloads.
#
# Coverage:
#   - Webroot permissions (read-only by default, writable with Easy Upgrade)
#   - temp/ directory always writable by www-data
#   - Startup security warnings (Easy Upgrade, plaintext password, http:// URL)
#   - PHP ini hardening (expose_php=Off, display_errors=Off,
#     session.upload_progress.enabled=Off)
#   - PHP version contains the CERT-EU 2026-018, 8.4.28 and 8.4.29 security fixes (>= 8.4.29)
#   - HTTP security response headers (X-Frame-Options, X-Content-Type-Options, …)
#   - Server header does not reveal Apache version
#   - Docker Secrets: DB_PASSWORD_FILE loads password from file

from __future__ import annotations

import re
import time
import uuid

import pytest

from conftest import (
    BOOT_TIMEOUT_FAST,
    DB_PASSWORD,
    REDCAP_COMMUNITY_PASSWORD,
    REDCAP_COMMUNITY_USER,
    REDCAP_DOCKER_IMAGE,
    REDCAP_TEST_VERSION,
    RedcapStack,
)

_CREDENTIALS = {
    "REDCAP_COMMUNITY_USER": REDCAP_COMMUNITY_USER,
    "REDCAP_COMMUNITY_PASSWORD": REDCAP_COMMUNITY_PASSWORD,
}
_BASE_ENV = {
    "REDCAP_VERSION": REDCAP_TEST_VERSION,
    **_CREDENTIALS,
}


# ── Webroot permission tests ───────────────────────────────────────────────────


@pytest.mark.timeout(300)
def test_webroot_readonly_by_default(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    With REDCAP_EASY_UPGRADE_ENABLE=false (the default), the webroot must be
    owned by root:www-data with mode 750 — www-data can traverse but not write.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    exit_code, out = redcap_stack.exec_run(
        "stat -c '%U %G %a' /var/www/html"
    )
    assert exit_code == 0, f"stat failed: {out}"
    out = out.strip()

    owner, group, mode = out.split()
    assert owner == "root", (
        f"Webroot must be owned by root (got {owner!r}). "
        "www-data as owner would allow the web process to write PHP files."
    )
    assert group == "www-data", f"Webroot group must be www-data, got {group!r}"

    # Mode 750: owner=rwx, group=r-x, others=---
    # Group must NOT have write permission (bit 4 of group octet = write).
    group_octet = int(mode[-2])  # e.g. "750" → '5'
    assert not (group_octet & 0b010), (
        f"Webroot group permission must not include write (mode={mode}). "
        "www-data is in the www-data group and would be able to create PHP files."
    )


@pytest.mark.timeout(300)
def test_webroot_temp_dir_owned_by_www_data(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    The temp/ directory inside the webroot must always be owned by www-data,
    because REDCap writes temporary files there regardless of Easy Upgrade setting.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    # 90-fix_permissions.sh always creates temp/ with www-data ownership — no mkdir needed.
    exit_code, out = redcap_stack.exec_run(
        "stat -c '%U %G' /var/www/html/temp"
    )
    assert exit_code == 0, f"stat on temp/ failed: {out}"
    owner, group = out.strip().split()

    assert owner == "www-data", (
        f"temp/ must be owned by www-data so REDCap can write temporary files, got {owner!r}"
    )
    assert group == "www-data", f"temp/ group must be www-data, got {group!r}"


@pytest.mark.timeout(300)
def test_webroot_writable_when_easy_upgrade_enabled(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    With REDCAP_EASY_UPGRADE_ENABLE=true, the webroot must be owned by www-data
    so REDCap's browser-based upgrade tool can write to it.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {**_BASE_ENV, "REDCAP_EASY_UPGRADE_ENABLE": "true"},
    )
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    exit_code, out = redcap_stack.exec_run(
        "stat -c '%U' /var/www/html"
    )
    assert exit_code == 0, f"stat failed: {out}"
    assert out.strip() == "www-data", (
        f"With REDCAP_EASY_UPGRADE_ENABLE=true the webroot must be owned by www-data "
        f"(got {out.strip()!r})"
    )


# ── Startup warning tests ──────────────────────────────────────────────────────


@pytest.mark.timeout(300)
def test_easy_upgrade_security_warning_in_logs(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Enabling REDCAP_EASY_UPGRADE_ENABLE=true must print a visible security
    warning in the container startup logs.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {**_BASE_ENV, "REDCAP_EASY_UPGRADE_ENABLE": "true"},
    )
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    assert "REDCAP_EASY_UPGRADE_ENABLE=true" in logs, (
        "Expected security warning about REDCAP_EASY_UPGRADE_ENABLE=true in startup logs."
        f"\nLogs:\n{logs}"
    )
    assert "SECURITY WARNING" in logs or "[SECURITY]" in logs, (
        "Expected a security warning label in startup logs when Easy Upgrade is enabled."
        f"\nLogs:\n{logs}"
    )


@pytest.mark.timeout(300)
def test_startup_warning_plaintext_community_password(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Setting REDCAP_COMMUNITY_PASSWORD as a plain env var (without the _FILE
    counterpart) must emit a security advisory in the startup logs.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    # _CREDENTIALS always passes REDCAP_COMMUNITY_PASSWORD as plain env var.
    assert "REDCAP_COMMUNITY_PASSWORD" in logs, (
        "Expected advisory about REDCAP_COMMUNITY_PASSWORD being a plain env var."
        f"\nLogs:\n{logs}"
    )
    assert "[SECURITY]" in logs, (
        "Expected a [SECURITY] label in logs when community password is a plain env var."
        f"\nLogs:\n{logs}"
    )


@pytest.mark.timeout(300)
def test_startup_warning_http_base_url_non_localhost(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    An http:// base URL combined with a non-localhost SERVER_NAME must produce
    a security advisory about unencrypted transport.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {
            **_BASE_ENV,
            "SERVER_NAME": "redcap.example.com",
            "RCCONF_redcap_base_url": "http://redcap.example.com",
            "APPLY_RCCONF_VARIABLES": "true",
        },
    )
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    assert "[SECURITY]" in logs, (
        "Expected a [SECURITY] advisory when http:// URL is used with a non-localhost server name."
        f"\nLogs:\n{logs}"
    )
    assert "http://" in logs, (
        "Expected the advisory to mention the http:// URL."
        f"\nLogs:\n{logs}"
    )


# ── PHP hardening tests ────────────────────────────────────────────────────────


@pytest.mark.timeout(300)
def test_php_expose_php_off(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    expose_php must be Off so that the PHP version is not revealed in the
    X-Powered-By response header.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    exit_code, out = redcap_stack.exec_run(
        "php -r \"echo ini_get('expose_php') ? 'ON' : 'OFF';\""
    )
    assert exit_code == 0, f"php -r failed: {out}"
    assert out.strip() == "OFF", (
        f"expose_php must be Off to suppress the X-Powered-By header, got {out.strip()!r}"
    )


@pytest.mark.timeout(300)
def test_php_display_errors_off(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    display_errors must be Off so that PHP errors are never exposed to end
    users (they go to the error log instead).
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    exit_code, out = redcap_stack.exec_run(
        "php -r \"echo ini_get('display_errors') ? 'ON' : 'OFF';\""
    )
    assert exit_code == 0, f"php -r failed: {out}"
    assert out.strip() == "OFF", (
        f"display_errors must be Off to prevent leaking error details, got {out.strip()!r}"
    )


def _run_php_in_image(docker_client, code: str) -> tuple[int, str]:
    """Run a php -r snippet in the bare image (no REDCap boot needed)."""
    container = docker_client.containers.run(
        REDCAP_DOCKER_IMAGE,
        entrypoint=["php"],
        command=["-r", code],
        detach=True,
    )
    try:
        result = container.wait()
        logs = container.logs().decode("utf-8", "replace").strip()
        return int(result.get("StatusCode", 1)), logs
    finally:
        container.remove(force=True)


@pytest.mark.timeout(60)
def test_first_boot_chown_only_touches_writable_dirs(docker_client) -> None:
    """
    40_set_edoc_perm.sh hands edocs/ and temp/ to www-data on the first start, but
    must leave REDCap's PHP files alone: with FIX_REDCAP_DIR_PERMISSIONS=false
    nothing else would take the write access away again.
    """
    script = (
        "mkdir -p /var/www/html/edocs /var/www/html/temp && touch /var/www/html/index.php && "
        ". /opt/redcap-docker/assets/scripts/startup-scripts/40_set_edoc_perm.sh >/dev/null && "
        "stat -c '%n %U' /var/www/html/index.php /var/www/html/edocs /var/www/html/temp"
    )
    container = docker_client.containers.run(
        REDCAP_DOCKER_IMAGE, entrypoint=["bash", "-c"], command=[script], detach=True
    )
    try:
        assert container.wait().get("StatusCode") == 0, container.logs().decode()
        owners = dict(line.split() for line in container.logs().decode().strip().splitlines())
    finally:
        container.remove(force=True)
    assert owners["/var/www/html/index.php"] == "root", f"webroot PHP must stay root-owned: {owners}"
    assert owners["/var/www/html/edocs"] == "www-data", f"edocs must be www-data-owned: {owners}"
    assert owners["/var/www/html/temp"] == "www-data", f"temp/ must be www-data-owned: {owners}"


_HEADER_PROBE = r"""
. /opt/redcap-docker/assets/scripts/startup-scripts/80_security_headers.sh >/dev/null
echo '<?php header("Permissions-Policy: camera=*"); header("X-Frame-Options: DENY"); echo "ok";' > /var/www/html/hdr.php
echo static > /var/www/html/hdr.txt
apache2-foreground >/dev/null 2>&1 &
for i in $(seq 1 50); do curl -s -o /dev/null http://localhost/hdr.txt && break; sleep 0.2; done
echo "== php"; curl -s -D - -o /dev/null http://localhost/hdr.php
echo "== static"; curl -s -D - -o /dev/null http://localhost/hdr.txt
"""

_DEFAULT_PP = "geolocation=(), camera=(), microphone=(), payment=()"


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "env, php_expected, static_expected",
    [
        # override (default): the image's values replace what PHP sends
        ({}, {"x-frame-options": ["SAMEORIGIN"], "permissions-policy": [_DEFAULT_PP]},
             {"x-frame-options": ["SAMEORIGIN"], "permissions-policy": [_DEFAULT_PP]}),
        # fallback: PHP's own values win, the image only fills in missing headers
        ({"HTTP_SECURITY_HEADERS_MODE": "fallback"},
             {"x-frame-options": ["DENY"], "permissions-policy": ["camera=*"]},
             {"x-frame-options": ["SAMEORIGIN"], "permissions-policy": [_DEFAULT_PP]}),
        # empty value: the image does not set that header, a custom value is used as given
        ({"HTTP_HEADER_X_FRAME_OPTIONS": "", "HTTP_HEADER_PERMISSIONS_POLICY": "geolocation=()"},
             {"x-frame-options": ["DENY"], "permissions-policy": ["geolocation=()"]},
             {"x-frame-options": [], "permissions-policy": ["geolocation=()"]}),
    ],
    ids=["override", "fallback", "custom-values"],
)
def test_security_headers_configurable(docker_client, env, php_expected, static_expected) -> None:
    """HTTP_HEADER_* and HTTP_SECURITY_HEADERS_MODE control the security headers (no REDCap needed)."""
    container = docker_client.containers.run(
        REDCAP_DOCKER_IMAGE, entrypoint=["bash", "-c"], command=[_HEADER_PROBE],
        environment={"SERVER_NAME": "localhost", **env}, detach=True,
    )
    try:
        container.wait()
        out = container.logs().decode("utf-8", "replace")
    finally:
        container.remove(force=True)
    php_part, _, static_part = out.partition("== static")

    def values(part: str, name: str) -> list[str]:
        return [line.split(":", 1)[1].strip() for line in part.splitlines()
                if line.lower().startswith(name + ":")]

    for name, expected in php_expected.items():
        assert values(php_part, name) == expected, f"PHP response {name}: {out}"
    for name, expected in static_expected.items():
        assert values(static_part, name) == expected, f"static response {name}: {out}"
    assert values(php_part, "x-content-type-options") == ["nosniff"], out


@pytest.mark.timeout(60)
def test_cron_php_ini_scan_dirs_load_php_ini_once(docker_client) -> None:
    """
    Cron mode hands PHP_INI_SCAN_DIR from get_php_ini_dirs to crond. It must not
    contain the directory of php.ini, or PHP parses php.ini twice and warns
    'Module "yaml" is already loaded' on every cron run.
    """
    script = (
        ". /opt/redcap-docker/assets/scripts/get_php_ini_dirs.sh && "
        "PHP_INI_SCAN_DIR=\"$(get_php_ini_dirs)\" php -r 'echo extension_loaded(\"yaml\") ? \"YAML_OK\" : \"NO_YAML\";' 2>&1"
    )
    container = docker_client.containers.run(
        REDCAP_DOCKER_IMAGE, entrypoint=["bash", "-c"], command=[script], detach=True
    )
    try:
        container.wait()
        out = container.logs().decode("utf-8", "replace")
    finally:
        container.remove(force=True)
    assert "already loaded" not in out, f"php.ini is parsed twice:\n{out}"
    assert "YAML_OK" in out, f"yaml extension must still be loaded:\n{out}"


@pytest.mark.timeout(60)
def test_php_startup_errors_not_displayed(docker_client) -> None:
    """display_startup_errors must be Off too, not only display_errors."""
    exit_code, out = _run_php_in_image(
        docker_client, "echo ini_get('display_startup_errors') ? 'ON' : 'OFF';"
    )
    assert exit_code == 0, f"php -r failed: {out}"
    assert out == "OFF", f"display_startup_errors must be Off, got {out!r}"


@pytest.mark.timeout(60)
def test_php_version_has_security_fixes(docker_client) -> None:
    """
    PHP must be at least 8.4.29: 8.4.27 fixes the unauthenticated RCE bugs
    CVE-2026-109618 and CVE-2026-109619 (CERT-EU advisory 2026-018), 8.4.28
    the session and date use-after-free bugs (CVE-2026-126714, CVE-2026-129496),
    8.4.29 the mod_php use-after-free after internal redirects (CVE-2026-151113),
    the GB18030 escaping bypass (CVE-2026-151070) and CVE-2026-150728.
    """
    exit_code, out = _run_php_in_image(
        docker_client, "echo version_compare(PHP_VERSION, '8.4.29', '>=') ? 'OK' : PHP_VERSION;"
    )
    assert exit_code == 0, f"php -r failed: {out}"
    assert out == "OK", f"PHP {out} lacks the 8.4.27/8.4.28/8.4.29 security fixes, need >= 8.4.29"


@pytest.mark.timeout(60)
def test_php_session_upload_progress_off(docker_client) -> None:
    """
    session.upload_progress.enabled must be Off (mitigation for CVE-2026-109619).
    """
    exit_code, out = _run_php_in_image(
        docker_client, "echo ini_get('session.upload_progress.enabled') ? 'ON' : 'OFF';"
    )
    assert exit_code == 0, f"php -r failed: {out}"
    assert out == "OFF", f"session.upload_progress.enabled must be Off, got {out!r}"


# ── HTTP response header tests ─────────────────────────────────────────────────


def _fetch_response_headers(redcap_stack: RedcapStack) -> str:
    """
    Make a HEAD request to http://localhost/ from inside the container and
    return the raw response header text.  Uses wget (always available in the
    image) with --server-response; stderr is merged so exec_run captures it.
    """
    exit_code, out = redcap_stack.exec_run(
        "wget -q --server-response -O /dev/null http://localhost/ 2>&1 || true"
    )
    return out


@pytest.mark.timeout(300)
def test_http_security_headers_present(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Apache must send the required HTTP security headers on every response:
    X-Frame-Options, X-Content-Type-Options, Referrer-Policy, Permissions-Policy.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    headers = _fetch_response_headers(redcap_stack).lower()

    assert "x-frame-options:" in headers, (
        "Missing X-Frame-Options header — clickjacking protection not in place."
        f"\nResponse headers:\n{headers}"
    )
    assert "x-content-type-options:" in headers, (
        "Missing X-Content-Type-Options header."
        f"\nResponse headers:\n{headers}"
    )
    assert "referrer-policy:" in headers, (
        "Missing Referrer-Policy header."
        f"\nResponse headers:\n{headers}"
    )
    assert "permissions-policy:" in headers, (
        "Missing Permissions-Policy header."
        f"\nResponse headers:\n{headers}"
    )


@pytest.mark.timeout(300)
def test_http_security_header_values(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Verify the specific values of the critical HTTP security headers.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    headers = _fetch_response_headers(redcap_stack).lower()

    assert "x-frame-options: sameorigin" in headers, (
        "X-Frame-Options must be SAMEORIGIN."
        f"\nResponse headers:\n{headers}"
    )
    assert "x-content-type-options: nosniff" in headers, (
        "X-Content-Type-Options must be nosniff."
        f"\nResponse headers:\n{headers}"
    )

    # REDCap sends some of these headers itself. Each must appear exactly once, with
    # the image's value (Permissions-Policy: REDCap's own value is more permissive).
    exit_code, raw = redcap_stack.exec_run(
        ["curl", "-s", "-D", "-", "-o", "/dev/null", "http://localhost/"]
    )
    assert exit_code == 0, f"curl failed: {raw}"
    lines = [line.strip().lower() for line in raw.splitlines()]
    for name in ("x-frame-options", "x-content-type-options", "referrer-policy", "permissions-policy"):
        found = [line for line in lines if line.startswith(name + ":")]
        assert len(found) == 1, f"{name} must be sent exactly once, got {found}\n{raw}"
    assert "permissions-policy: geolocation=(), camera=(), microphone=(), payment=()" in lines, raw


@pytest.mark.timeout(300)
def test_server_header_does_not_reveal_version(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    The Server response header must not reveal the Apache version string.
    With ServerTokens Prod, it should contain only "Apache" (no version number).
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    headers = _fetch_response_headers(redcap_stack)

    server_line = next(
        (l for l in headers.splitlines() if l.strip().lower().startswith("server:")),
        None,
    )
    if server_line is None:
        # No Server header at all is also acceptable (mod_headers unset it)
        return

    assert not re.search(r"Apache/\d", server_line, re.IGNORECASE), (
        f"Server header must not expose the Apache version (ServerTokens Prod). "
        f"Got: {server_line.strip()!r}"
    )


@pytest.mark.timeout(300)
def test_x_powered_by_header_absent(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    The X-Powered-By header must not be present in responses.
    It can reveal PHP version details; suppressed by expose_php=Off and
    mod_headers unset directive.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    headers = _fetch_response_headers(redcap_stack).lower()

    assert "x-powered-by:" not in headers, (
        "X-Powered-By header must be suppressed to avoid revealing PHP version details."
        f"\nResponse headers:\n{headers}"
    )


# ── Docker Secrets tests ───────────────────────────────────────────────────────


@pytest.mark.timeout(300)
def test_docker_secret_db_password_file(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
    docker_client,
) -> None:
    """
    DB_PASSWORD_FILE must be read by 05_load_secrets.sh and used in place of
    DB_PASSWORD.  The container must boot successfully when DB_PASSWORD is
    empty and the real password is supplied only via a mounted secrets file.
    """
    secret_vol_name = f"rctest_secret_{uuid.uuid4().hex[:8]}"
    secret_vol = docker_client.volumes.create(secret_vol_name)

    try:
        # Write the DB password into the volume using a transient Alpine container.
        docker_client.containers.run(
            "alpine",
            command=["sh", "-c", f"echo -n '{DB_PASSWORD}' > /secrets/db_password"],
            volumes={secret_vol_name: {"bind": "/secrets", "mode": "rw"}},
            remove=True,
        )

        vol, dump = installed_a_snapshot
        # Pass DB_PASSWORD="" to force the secret-file path through 05_load_secrets.sh.
        # extra_env keys override the defaults in _create_redcap.
        redcap_stack.start_from_snapshot(
            vol, dump,
            {
                **_BASE_ENV,
                "DB_PASSWORD": "",                   # intentionally empty
                "DB_PASSWORD_FILE": "/run/secrets/db_password",
            },
            extra_volumes={secret_vol_name: "/run/secrets"},
        )

        logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

        # The secret loader must confirm it read the file.
        assert "Loaded DB_PASSWORD from /run/secrets/db_password" in logs, (
            "Expected '[SECRETS] Loaded DB_PASSWORD from ...' message in startup logs, "
            "indicating the password was read from the file.\n"
            f"Logs:\n{logs}"
        )

    finally:
        try:
            secret_vol.remove(force=True)
        except Exception:
            pass


@pytest.mark.timeout(300)
def test_docker_secret_missing_file_warns_but_continues(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    If DB_PASSWORD_FILE points to a non-existent file, the container must log
    a warning but still continue booting (using whatever DB_PASSWORD is set to).
    The secret loader must not abort startup on a missing file.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {
            **_BASE_ENV,
            # Real password so the container can actually connect to MySQL
            "DB_PASSWORD": DB_PASSWORD,
            # Points to a path that does not exist inside the container
            "DB_PASSWORD_FILE": "/run/secrets/nonexistent_file",
        },
    )

    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    assert "nonexistent_file" in logs, (
        "Expected a warning mentioning the missing secret file path."
        f"\nLogs:\n{logs}"
    )
    assert "WARNING" in logs, (
        "Expected a WARNING in logs for a missing _FILE path."
        f"\nLogs:\n{logs}"
    )


@pytest.mark.timeout(180)
def test_docker_secret_loaded_in_cron_mode(docker_client) -> None:
    """
    Regression test: cron mode (CRON_MODE=true) must also load Docker Secrets.

    The cron branch of container_start.sh does NOT source the startup-scripts/*.sh
    glob, so 05_load_secrets.sh has to be sourced explicitly there — otherwise a
    cron container configured only via DB_PASSWORD_FILE boots with an empty
    DB_PASSWORD and the cron job (cron.php → database.php) cannot reach MySQL.

    This needs neither a database nor REDCap source files: cron mode boots
    crond regardless. We assert the secret was loaded AND that it made it into
    the environment snapshot that is handed to busybox crond.
    """
    suffix = uuid.uuid4().hex[:8]
    secret_value = f"cronsecret_{suffix}"
    secret_vol_name = f"rctest_cronsecret_{suffix}"
    secret_vol = docker_client.volumes.create(secret_vol_name)
    container = None

    try:
        # Write the DB password into the volume using a transient Alpine container.
        docker_client.containers.run(
            "alpine",
            command=["sh", "-c", f"printf '%s' '{secret_value}' > /secrets/db_password"],
            volumes={secret_vol_name: {"bind": "/secrets", "mode": "rw"}},
            remove=True,
        )

        container = docker_client.containers.run(
            REDCAP_DOCKER_IMAGE,
            name=f"rctest_cron_{suffix}",
            environment={
                "CRON_MODE": "true",
                "CRON_INTERVAL": "*/5 * * * *",
                "DB_HOSTNAME": "db",
                "DB_NAME": "redcap",
                "DB_USERNAME": "redcap",
                "DB_PASSWORD": "",  # intentionally empty — must come from the file
                "DB_PASSWORD_FILE": "/run/secrets/db_password",
                "DB_SALT": "irrelevant_for_this_test",
            },
            volumes={secret_vol_name: {"bind": "/run/secrets", "mode": "ro"}},
            detach=True,
        )

        # Wait for the secret-loader log line to appear.
        deadline = time.monotonic() + 60
        logs = ""
        while time.monotonic() < deadline:
            logs = container.logs().decode("utf-8", "replace")
            if "Loaded DB_PASSWORD from /run/secrets/db_password" in logs:
                break
            time.sleep(2)

        assert "Loaded DB_PASSWORD from /run/secrets/db_password" in logs, (
            "Expected the secret loader to run in CRON_MODE and load DB_PASSWORD "
            "from the mounted file.\nLogs:\n" + logs
        )

        # The crucial part: the loaded value must reach the environment snapshot
        # that container_start.sh writes for busybox crond. Without the fix this
        # file holds DB_PASSWORD="" because the secret was never loaded.
        exit_code, out = container.exec_run(
            ["grep", "DB_PASSWORD", "/etc/container-environment.sh"]
        )
        env_dump = out.decode("utf-8", "replace") if out else ""
        assert exit_code == 0, (
            "Expected DB_PASSWORD in the cron environment snapshot.\n"
            f"grep exit {exit_code}\nFile contents:\n{env_dump}"
        )
        assert secret_value in env_dump, (
            "The secret value must be present in the cron environment snapshot "
            "handed to busybox crond.\n"
            f"Snapshot DB_PASSWORD lines:\n{env_dump}"
        )

        # The snapshot holds every secret and root may source it: www-data (the cron
        # job user) may read it, but must not be able to change it, others see nothing.
        exit_code, out = container.exec_run(["stat", "-c", "%U:%G %a", "/etc/container-environment.sh"])
        assert out.decode().strip() == "root:www-data 640", (
            f"Cron environment snapshot must be root:www-data 640, got {out.decode().strip()!r}"
        )

    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception:
                pass
        try:
            secret_vol.remove(force=True)
        except Exception:
            pass


# ── msmtp config file permissions ──────────────────────────────────────────────

# The minimal Linux capability set documented in SECURITY.md for production
# deployments. Note it intentionally does NOT include FOWNER: changing the mode
# of a file root no longer owns requires FOWNER, and DAC_OVERRIDE does not cover
# it. 60_generate_msmtp_config.sh must therefore set the mode while root still
# owns the file (chmod before chown) so it works under exactly this set.
_DOC_CAP_DROP = ["ALL"]
_DOC_CAP_ADD = ["CHOWN", "DAC_OVERRIDE", "SETUID", "SETGID", "NET_BIND_SERVICE"]

_MSMTP_ENV = {
    "MSMTP_host": "smtp.example.com",
    "MSMTP_port": "587",
    "MSMTP_auth": "on",
    "MSMTP_user": "redcap@example.com",
    "MSMTP_password": "supersecret",  # makes the file security-sensitive
    "MSMTP_tls": "on",
    "MSMTP_tls_starttls": "on",
}


@pytest.mark.timeout(300)
def test_msmtprc_secure_under_documented_capabilities(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Regression test for issue #7.

    Under the minimal capability set documented in SECURITY.md (which omits
    FOWNER), /etc/msmtprc must still end up owned by www-data with mode 0600.

    Before the fix, 60_generate_msmtp_config.sh did `chown www-data` then
    `chmod 600`. With FOWNER dropped, the chmod failed
    ("chmod: ... Operation not permitted") and left the password-containing file
    world-readable at 0644, so the mail process could not use it.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {**_BASE_ENV, **_MSMTP_ENV},
        cap_drop=_DOC_CAP_DROP,
        cap_add=_DOC_CAP_ADD,
    )
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    assert "Operation not permitted" not in logs, (
        "A chmod/chown in the startup scripts failed under the documented "
        "minimal capability set.\nLogs:\n" + logs
    )

    exit_code, out = redcap_stack.exec_run("stat -c '%U %G %a' /etc/msmtprc")
    assert exit_code == 0, f"stat on /etc/msmtprc failed: {out}"
    owner, group, mode = out.strip().split()

    assert owner == "www-data", (
        f"/etc/msmtprc must be owned by www-data so the mail process can read it "
        f"(got {owner!r})"
    )
    assert group == "www-data", f"/etc/msmtprc group must be www-data, got {group!r}"
    assert mode == "600", (
        f"/etc/msmtprc must be mode 600 — it contains the SMTP password "
        f"(got {mode!r}). 0644 would leave the password world-readable."
    )


@pytest.mark.timeout(300)
def test_msmtprc_secure_after_in_place_restart(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Regression test for the container-restart case of issue #7.

    On an in-place restart, /etc/msmtprc persists in the container's writable
    layer owned by www-data from the previous boot. A plain '>' redirect keeps
    that ownership, so chmod (without FOWNER) would fail again — unless the
    script removes the file first and recreates it owned by root. This verifies
    the file is still www-data:www-data 0600 after a restart.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(
        vol, dump,
        {**_BASE_ENV, **_MSMTP_ENV},
        cap_drop=_DOC_CAP_DROP,
        cap_add=_DOC_CAP_ADD,
    )
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    boot2 = redcap_stack.reboot_in_place(timeout=BOOT_TIMEOUT_FAST)
    assert RedcapStack.BOOT_MARKER in boot2, (
        "Container did not reach the boot marker after in-place restart.\n"
        "Restart logs:\n" + boot2
    )
    assert "Operation not permitted" not in boot2, (
        "A chmod/chown failed on restart under the documented capability set — "
        "the pre-existing www-data-owned /etc/msmtprc was not reset to root.\n"
        "Restart logs:\n" + boot2
    )

    exit_code, out = redcap_stack.exec_run("stat -c '%U %G %a' /etc/msmtprc")
    assert exit_code == 0, f"stat on /etc/msmtprc failed: {out}"
    owner, group, mode = out.strip().split()
    assert (owner, group, mode) == ("www-data", "www-data", "600"), (
        f"After in-place restart /etc/msmtprc must remain www-data:www-data 600, "
        f"got {owner}:{group} {mode}"
    )


# ── Webroot permission-fix efficiency (issue #11) ──────────────────────────────
#
# 90-fix_permissions.sh must not re-apply ownership/mode to files that are
# already correct. Re-chmod/chown of the whole webroot on every boot is what
# makes startup take minutes on installs with several REDCap versions.


def _ctimes(stack: RedcapStack, paths: list[str]) -> dict[str, str]:
    """
    Return {path: ctime_epoch} for the given paths, read via a single stat call.
    ctime (%Z) changes whenever a file's mode or ownership is touched — even when
    the resulting bits are identical — so it is a precise probe for a redundant
    chmod/chown.
    """
    exit_code, out = stack.exec_run("stat -c '%n %Z' " + " ".join(paths))
    assert exit_code == 0, f"stat failed: {out}"
    result: dict[str, str] = {}
    for line in out.strip().splitlines():
        name, _, ctime = line.rpartition(" ")
        result[name] = ctime
    return result


@pytest.mark.timeout(300)
def test_fix_permissions_is_idempotent_on_restart(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Regression test for issue #11.

    After the first boot has normalised the webroot to root:www-data 640/750,
    an in-place restart must NOT touch those files again — files already in the
    target state should be skipped. We probe this via ctime: a redundant chmod or
    chown bumps a file's ctime even though the resulting bits are unchanged.

    Before the fix, 90-fix_permissions.sh ran an unconditional `chown -R` plus a
    `find ... -exec chmod` over the entire webroot on every boot, so every file's
    ctime advanced on each restart — the bottleneck that made startup take
    minutes with several installed REDCap versions. This test fails against that
    behaviour and passes once the passes are filtered to skip already-correct
    files.

    Scope note: temp/ and edocs/ are intentionally excluded — the script
    legitimately (re)asserts their www-data ownership on every boot, so their
    ctime is expected to move. The bulk of the webroot (the redcap_v* install
    trees) is what must stay untouched.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    # Sample files from the installed REDCap trees that are already in the
    # canonical read-only state. Any of these being touched again on restart is a
    # redundant permission operation.
    exit_code, out = redcap_stack.exec_run(
        "find /var/www/html/redcap_v* -type f -user root -group www-data "
        "-perm 640 2>/dev/null | head -50"
    )
    assert exit_code == 0, f"find failed: {out}"
    sample = [line for line in out.strip().splitlines() if line.strip()]
    assert len(sample) >= 10, (
        "Expected the installed REDCap tree to contain files already at "
        f"root:www-data 640 after the first boot; found {len(sample)}.\n{out}"
    )

    before = _ctimes(redcap_stack, sample)

    boot2 = redcap_stack.reboot_in_place(timeout=BOOT_TIMEOUT_FAST)
    assert RedcapStack.BOOT_MARKER in boot2, (
        "Container did not reach the boot marker after in-place restart.\n"
        "Restart logs:\n" + boot2
    )

    after = _ctimes(redcap_stack, sample)

    changed = [p for p in sample if before.get(p) != after.get(p)]
    assert not changed, (
        f"{len(changed)} of {len(sample)} already-correct webroot files were "
        "re-chmod/chown'd on an unchanged restart — 90-fix_permissions.sh is not "
        "skipping files that already match the target ownership/mode. This is the "
        "startup bottleneck in issue #11.\nExamples: " + ", ".join(changed[:5])
    )


@pytest.mark.timeout(300)
def test_fix_permissions_recovers_webroot_under_minimal_caps(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    Regression guard tying issue #11 back to issue #7.

    When a webroot is currently owned by www-data (e.g. after running in Easy
    Upgrade mode) and the container is then restarted in production mode, the
    permission fix must re-assert root:www-data 750/640 while running under the
    documented minimal capability set — which omits FOWNER.

    This pins the ordering constraint: ownership must be reset to root *before*
    any chmod, because root cannot chmod a www-data-owned file without FOWNER
    (DAC_OVERRIDE does not cover it). A fix that reorders to chmod-before-chown
    would raise "Operation not permitted" here and leave the webroot writable.
    """
    vol, dump = installed_a_snapshot

    # 1. Boot in Easy Upgrade mode so the whole webroot becomes www-data-owned.
    redcap_stack.start_from_snapshot(
        vol, dump,
        {**_BASE_ENV, "REDCAP_EASY_UPGRADE_ENABLE": "true"},
    )
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)
    owner, _, _ = redcap_stack.stat_path("/var/www/html")
    assert owner == "www-data", (
        f"Setup precondition failed: Easy Upgrade mode should leave the webroot "
        f"owned by www-data, got {owner!r}"
    )

    # 2. Restart in production mode under the minimal cap set (no FOWNER).
    redcap_stack.restart_redcap(
        {**_BASE_ENV, "REDCAP_EASY_UPGRADE_ENABLE": "false"},
        cap_drop=_DOC_CAP_DROP,
        cap_add=_DOC_CAP_ADD,
    )
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    assert "Operation not permitted" not in logs, (
        "A chmod/chown in 90-fix_permissions.sh failed under the documented "
        "minimal capability set — ownership must be reset to root before chmod "
        "so no FOWNER is needed.\nLogs:\n" + logs
    )

    owner, group, mode = redcap_stack.stat_path("/var/www/html")
    assert (owner, group, mode) == ("root", "www-data", "750"), (
        f"After switching back to production mode the webroot must be "
        f"root:www-data 750, got {owner}:{group} {mode}"
    )

    # A file deep in the install tree must also be reset to the read-only state.
    exit_code, out = redcap_stack.exec_run(
        "find /var/www/html/redcap_v* -type f 2>/dev/null | head -1"
    )
    assert exit_code == 0 and out.strip(), f"could not find a sample webroot file: {out}"
    sample_file = out.strip().splitlines()[0]
    owner, group, mode = redcap_stack.stat_path(sample_file)
    assert (owner, group, mode) == ("root", "www-data", "640"), (
        f"After switching back to production mode {sample_file} must be "
        f"root:www-data 640, got {owner}:{group} {mode}"
    )


# ── CVE-2026-90817 request guard ───────────────────────────────────────────────
#
# The guard (container_assets/php/request_guard.php, auto_prepend_file) runs
# before REDCap, so it answers 403 even for an invalid survey hash. That lets
# these tests run without creating a project/survey. The positive exploit check
# against a real public survey was done by hand (see SECURITY.md).

_FAKE_SURVEY = "/surveys/?s=XXXXXXXXXX"

# (description, query appended to _FAKE_SURVEY)
_CVE_2026_90817_ATTACKS = [
    ("template exploit, double-encoded index.php", "&__passthru=%2569ndex.php&route=ParcelController%3Ashow"),
    ("triple-encoded index.php", "&__passthru=%252569ndex.php&route=ParcelController%3Ashow"),
    ("array __passthru", "&__passthru[]=index.php&route=ParcelController%3Ashow"),
    ("index.php passthru with non-allow-listed route", "&__passthru=index.php&route=DataImportController%3Aindex"),
    ("double-encoded route", "&__passthru=index.php&route=PdfController%253Aindex"),
    ("PHP stream wrapper in survey param", "&x=php%3A%2F%2Ffilter%2Fresource%3D%2Fetc%2Fpasswd"),
    ("data: URL without slashes in survey param", "&x=data%3Atext%2Fplain%3Bbase64%2CPD9waHAgcGhwaW5mbygpOw%3D%3D"),
]
_CVE_2026_90817_LEGIT = [
    ("survey page", ""),
    ("image_view passthru", "&__passthru=DataEntry%2Fimage_view.php&id=1&doc_id_hash=x"),
    ("PDF passthru with allowed route", "&__passthru=index.php&route=PdfController:index"),
    ("free text mentioning data:", "&x=Missing+data%3A+none%2C+see+notes"),
]


def _http_status(redcap_stack: RedcapStack, path_and_query: str) -> str:
    exit_code, out = redcap_stack.exec_run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", f"http://localhost{path_and_query}"]
    )
    assert exit_code == 0, f"curl failed for {path_and_query}: {out}"
    return out.strip()


def _cve_2026_90817_affected(v: str) -> bool:
    """Python mirror of is_affected_by_cve_2026_90817() in 190-security-advisories.php."""
    t = tuple(int(x) for x in v.split("."))
    if t < (13, 3, 0):
        return False
    if (16, 0, 49) <= t < (16, 1, 0) or (17, 3, 10) <= t < (17, 4, 0) or t >= (17, 4, 4):
        return False
    return True


@pytest.mark.timeout(60)
def test_request_guard_is_prepended(docker_client) -> None:
    """The request guard must be wired in via auto_prepend_file."""
    exit_code, out = _run_php_in_image(docker_client, "echo ini_get('auto_prepend_file');")
    assert exit_code == 0, f"php -r failed: {out}"
    assert out == "/opt/redcap-docker/assets/php/request_guard.php", (
        f"auto_prepend_file must point at the request guard, got {out!r}"
    )


@pytest.mark.timeout(300)
def test_request_guard_blocks_cve_2026_90817(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """Known exploit variants get 403; legitimate survey passthrough URLs do not."""
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    for desc, query in _CVE_2026_90817_ATTACKS:
        status = _http_status(redcap_stack, _FAKE_SURVEY + query)
        assert status == "403", f"Attack not blocked ({desc}): HTTP {status} for {query}"

    for desc, query in _CVE_2026_90817_LEGIT:
        status = _http_status(redcap_stack, _FAKE_SURVEY + query)
        assert status != "403", f"Legitimate request blocked ({desc}): HTTP {status} for {query}"

    assert "[redcap-docker request-guard] BLOCKED" in redcap_stack.logs(), (
        "Blocked requests must be logged so operators can spot exploitation attempts."
    )


@pytest.mark.timeout(300)
def test_writable_webroot_dirs_do_not_serve_php(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """
    temp/ (exports and other temporary files) and the default edocs/ (user uploads)
    must not be reachable over HTTP at all, even before REDCap writes its own
    temp/.htaccess. A .php file in temp/ must not run either.
    """
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    exit_code, out = redcap_stack.exec_run(
        ["bash", "-c",
         "mkdir -p /var/www/html/edocs && "
         "echo '<?php echo \"RCE\";' > /var/www/html/temp/rctest.php && "
         "rm -f /var/www/html/temp/.htaccess && echo export > /var/www/html/temp/PID1_rctest.csv && "
         "echo upload > /var/www/html/edocs/rctest.txt"]
    )
    assert exit_code == 0, f"Could not write test files: {out}"

    assert _http_status(redcap_stack, "/temp/rctest.php") == "403", "PHP in temp/ must not be served"
    assert _http_status(redcap_stack, "/temp/PID1_rctest.csv") == "403", "temp/ files must not be downloadable"
    assert _http_status(redcap_stack, "/edocs/rctest.txt") == "403", "edocs/ must not be reachable over HTTP"


@pytest.mark.timeout(300)
def test_request_guard_can_be_disabled(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """REDCAP_REQUEST_GUARD=false turns the guard off (escape hatch for false positives)."""
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, {**_BASE_ENV, "REDCAP_REQUEST_GUARD": "false"})
    redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    status = _http_status(redcap_stack, _FAKE_SURVEY + _CVE_2026_90817_ATTACKS[0][1])
    assert status != "403", f"Guard still active with REDCAP_REQUEST_GUARD=false (HTTP {status})"


@pytest.mark.timeout(300)
def test_cve_2026_90817_boot_warning(
    redcap_stack: RedcapStack,
    installed_a_snapshot: tuple[str, bytes],
) -> None:
    """Boot logs warn about CVE-2026-90817 if, and only if, the installed version is affected."""
    vol, dump = installed_a_snapshot
    redcap_stack.start_from_snapshot(vol, dump, _BASE_ENV)
    logs = redcap_stack.assert_booted(timeout=BOOT_TIMEOUT_FAST)

    version = redcap_stack.get_redcap_version()
    assert version, "Could not read redcap_version from the DB"
    warned = "is affected by CVE-2026-90817" in logs
    assert warned == _cve_2026_90817_affected(version), (
        f"REDCap v{version}: expected warning={_cve_2026_90817_affected(version)}, got {warned}"
    )
