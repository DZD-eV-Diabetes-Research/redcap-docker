# Tests for the detection of REDCap version directories one level too deep (#31).
#
# REDCap's zip archives contain a top-level redcap/ folder; unpacked into the
# mounted webroot, the version directory lands at <webroot>/redcap/redcap_vX.Y.Z.
#
# These run against empty, fake redcap_v* directories inside the built image.
# They perform NO download, need NO database and add no load to the community
# portal. See tests/README.md.

import docker
import pytest

from conftest import REDCAP_DOCKER_IMAGE

_START = "/opt/redcap-docker/assets/scripts/container_start.sh"
_DETECT = "/opt/redcap-docker/assets/scripts/startup-scripts/079-detect-nested-version-dirs.php"
_UPGRADE = "/usr/bin/redcap-upgrade"
_WEBROOT = "/var/www/html"


def _run(
    docker_client: docker.DockerClient,
    dirs: list[str],
    command: str,
    environment: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Create dirs (relative to the webroot) in a fresh container, then run command."""
    mkdirs = " ".join(f"'{_WEBROOT}/{d}'" for d in dirs)
    script = f"mkdir -p {mkdirs} && {command}" if dirs else command
    container = docker_client.containers.run(
        REDCAP_DOCKER_IMAGE,
        entrypoint=["bash", "-c"],
        command=[script],
        environment=environment or {},
        detach=True,
    )
    try:
        result = container.wait(timeout=60)
        logs = container.logs().decode("utf-8", "replace")
        return int(result.get("StatusCode", 1)), logs
    finally:
        container.remove(force=True)


# ── Fresh install: nothing at the top level (container_start.sh) ─────────────


@pytest.mark.timeout(120)
@pytest.mark.parametrize("redcap_version", ["", "99.1.2"])
def test_start_fails_with_hint_for_nested_fresh_install(
    docker_client: docker.DockerClient, redcap_version: str
) -> None:
    """
    Only <webroot>/redcap/redcap_vX.Y.Z exists: the container must stop and name
    the nested directory and the fix. With REDCAP_VERSION set it must stop too,
    instead of downloading REDCap on top of the misplaced files.
    """
    env = {"REDCAP_VERSION": redcap_version} if redcap_version else {}
    code, out = _run(docker_client, ["redcap/redcap_v99.1.2"], _START, env)

    assert code == 1, f"expected exit 1, got {code}.\nOutput:\n{out}"
    assert "one level deeper" in out, out
    assert f"{_WEBROOT}/redcap/redcap_v99.1.2" in out, out
    assert "mv './data/redcap/redcap/'* ./data/redcap/" in out, out
    assert "Several folders" not in out, out
    assert "[RECONCILER]" not in out, "reconciler must not run for a nested fresh install"


@pytest.mark.timeout(120)
def test_start_names_every_parent_folder(docker_client: docker.DockerClient) -> None:
    """The hint must name the folders that were found, not assume 'redcap/'."""
    code, out = _run(
        docker_client, ["redcap 17/redcap_v17.3.34", "old/redcap_v16.0.49"], _START
    )

    assert code == 1, out
    assert "mv './data/redcap/redcap 17/'* ./data/redcap/" in out, out
    assert "mv './data/redcap/old/'* ./data/redcap/" in out, out
    assert "Several folders contain REDCap" in out, out


@pytest.mark.timeout(120)
def test_start_finds_nested_version_behind_symlink(docker_client: docker.DockerClient) -> None:
    code, out = _run(
        docker_client,
        [],
        f"mkdir -p /srv/unpacked/redcap_v17.3.34 && ln -s /srv/unpacked {_WEBROOT}/redcap && {_START}",
    )

    assert code == 1, out
    assert f"{_WEBROOT}/redcap/redcap_v17.3.34" in out, out


@pytest.mark.timeout(120)
def test_start_stops_when_top_level_name_is_not_a_version(
    docker_client: docker.DockerClient,
) -> None:
    """
    A top-level 'redcap_v17.3.34_old' is not a version directory for the PHP
    side, so it must not let a nested-only webroot through either.
    """
    code, out = _run(
        docker_client, ["redcap_v16.0.49_old", "redcap/redcap_v17.3.34"], _START
    )

    assert code == 1, out
    assert "one level deeper" in out, out


@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    "dirs",
    [
        ["edocs/redcap_vX", "temp/some_dir"],
        # hidden folders are skipped, like the PHP check does
        [".trash/redcap_v17.3.34"],
    ],
)
def test_start_keeps_plain_error_without_nested_dirs(
    docker_client: docker.DockerClient, dirs: list[str]
) -> None:
    """Unrelated subfolders must not be mistaken for a nested REDCap."""
    code, out = _run(docker_client, dirs, _START)

    assert code == 1, out
    assert "No REDCap files found" in out, out
    assert "one level deeper" not in out, out


# ── Existing install with a nested version (079 startup script) ──────────────


@pytest.mark.timeout(120)
def test_detect_warns_about_newer_nested_version(docker_client: docker.DockerClient) -> None:
    code, out = _run(
        docker_client,
        ["redcap_v16.0.49", "redcap/redcap_v17.3.34"],
        f"php -f {_DETECT}",
        {"REDCAP_VERSION": "17.3.34"},
    )

    assert code == 0, f"the check must never block startup.\nOutput:\n{out}"
    assert "[NESTED-DIRS] WARNING" in out, out
    assert f"{_WEBROOT}/redcap/redcap_v17.3.34" in out, out
    assert "newest there: redcap_v16.0.49" in out, out
    assert "REDCAP_VERSION=17.3.34 matches" in out, out
    assert "mv './data/redcap/redcap/redcap_v17.3.34' './data/redcap/'" in out, out
    assert "rm -rf" not in out, out


@pytest.mark.timeout(120)
@pytest.mark.parametrize("nested", ["16.0.49", "15.0.1"])
def test_detect_calls_same_or_older_nested_version_a_stray_copy(
    docker_client: docker.DockerClient, nested: str
) -> None:
    """A nested copy of the installed or an older version must not be moved up."""
    code, out = _run(
        docker_client,
        ["redcap_v16.0.49", f"redcap/redcap_v{nested}"],
        f"php -f {_DETECT}",
        {"REDCAP_VERSION": "16.0.49"},
    )

    assert code == 0, out
    assert "[NESTED-DIRS] WARNING" in out, out
    assert f"rm -rf './data/redcap/redcap/redcap_v{nested}'" in out, out
    assert "mv '" not in out, out
    assert "reconciler does not look there" not in out, out


@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    "dirs",
    [
        ["redcap_v16.0.49"],
        # subfolders of a real version directory are not misplaced versions
        ["redcap_v16.0.49/redcap_v1.2.3"],
        # names that only look similar
        ["redcap_v16.0.49", "modules/redcap_v_helper_v1.0.0", "backup/redcap_v16"],
        # hidden folders are skipped
        ["redcap_v16.0.49", ".trash/redcap_v17.3.34"],
    ],
)
def test_detect_is_silent_without_nested_versions(
    docker_client: docker.DockerClient, dirs: list[str]
) -> None:
    code, out = _run(docker_client, dirs, f"php -f {_DETECT}")

    assert code == 0, out
    assert "[NESTED-DIRS]" not in out, out


# ── redcap-upgrade --zip: version from the real REDCap file names ────────────


@pytest.mark.timeout(120)
@pytest.mark.parametrize(
    "filename",
    ["redcap17.3.34_upgrade.zip", "redcap17.3.34.zip", "redcap_v17.3.34.zip"],
)
def test_upgrade_infers_version_from_zip_name(
    docker_client: docker.DockerClient, filename: str
) -> None:
    """
    Only the version detection is checked: the upgrade itself stops afterwards
    (empty zip, no database), which is expected here.
    """
    _, out = _run(
        docker_client, [], f"touch /tmp/{filename} && {_UPGRADE} --zip /tmp/{filename}"
    )

    assert "Detected version 17.3.34 from zip filename." in out, out


@pytest.mark.timeout(120)
def test_upgrade_rejects_zip_name_without_version(docker_client: docker.DockerClient) -> None:
    code, out = _run(docker_client, [], f"touch /tmp/redcap.zip && {_UPGRADE} --zip /tmp/redcap.zip")

    assert code == 1, out
    assert "Cannot infer version from zip filename" in out, out
