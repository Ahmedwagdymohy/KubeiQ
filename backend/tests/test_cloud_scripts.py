"""deploy/cloud: what the commands must never do (ADR 0085).

The commands run for real, in bash, against a stand-in for ``docker`` that records every call.
Each test breaks one thing and checks that no customer was deleted, exposed or overwritten.
"""

import os
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

CLOUD = Path(__file__).resolve().parents[2] / "deploy" / "cloud"
BASH = shutil.which("bash") or "bash"
pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("openssl") is None, reason="needs bash and openssl"
)

DOCKER = r"""#!/usr/bin/env bash
# A stand-in for docker: records the call, answers as a healthy host would unless told otherwise.
printf 'docker %s\n' "$*" | tr '\n' ' ' >>"$FAKE/calls.log"; echo >>"$FAKE/calls.log"
[ "$1" = --context ] && shift 2
case "$1" in
  cp) cat "${3%/.}"/sites/*.caddy >>"$FAKE/sites.log" 2>/dev/null; echo ---- >>"$FAKE/sites.log" ;;
  info) cat "$FAKE/docker-id" ;;
  context) echo default ;;
  compose) exit 0 ;;
  inspect)
    case "$3" in *Health*) echo healthy ;; *Running*) echo true ;; *Status*) echo running ;; esac ;;
  exec)
    shift
    while [ "${1#-}" != "$1" ]; do case "$1" in -e) shift 2 ;; *) shift ;; esac; done
    container="$1"; shift
    case "$1" in
      psql)
        case "$*" in
          *"SELECT oid"*kubeiq_restore*) echo 111 ;;
          *"SELECT oid"*kubeiq_before_restore*) ;;
          *"SELECT oid"*)
            # "oid-changes-later": right after the swap, and different when it is asked again.
            n=$(($(cat "$FAKE/asked" 2>/dev/null || echo 0) + 1)); echo "$n" >"$FAKE/asked"
            if [ -f "$FAKE/oid-changes-later" ] && [ "$n" -gt 1 ]; then echo 222; exit 0; fi
            cat "$FAKE/oid" ;;
          *RENAME*) [ -f "$FAKE/fail-rename" ] && { echo "it is in use" >&2; exit 3; } ;;
        esac ;;
      pg_dump) [ -f "$FAKE/fail-dump" ] && exit 1; printf 'DUMP-OF-%s' "$container" ;;
      pg_restore)
        cat >/dev/null
        case " $* " in
          *" --list "*) [ -f "$FAKE/fail-list" ] && exit 1 ;;
          *) [ -f "$FAKE/fail-load" ] && exit 1 ;;
        esac ;;
      python)
        case "$4" in
          *settings/about*) echo "0.7.0 $(cat "$FAKE/hosted")" ;;
          *KUBEIQ_FIRST_ADMIN*) echo "password=one-time" ;;
          */proc/net/route*) cat "$FAKE/egress" ;;
          *kq-edge*) echo 200 ;;
        esac ;;
    esac ;;
esac
exit 0
"""

# Tools that can be made to fail the way a full disk makes them fail.
TOOL = r"""#!/usr/bin/env bash
case "__NAME__" in
  cp) if [ -f "$FAKE/fail-cp" ]; then case " $* " in *secrets.env*) exit 1 ;; esac; fi ;;
  tar)
    if [ -f "$FAKE/fail-tar" ] && [ "$1" = -czf ]; then printf 'half' >"$2"; exit 1; fi ;;
  openssl)
    if [ "$1" = enc ] && [ "$2" != -d ]; then
      out=""; prev=""
      for a in "$@"; do [ "$prev" = -out ] && out="$a"; prev="$a"; done
      [ -f "$FAKE/fail-enc" ] && { printf 'half' >"$out"; exit 1; }
      # Says it worked and wrote half a file: only reading the archive back finds this.
      [ -f "$FAKE/fail-enc-quietly" ] && { printf 'Salted__half' >"$out"; exit 0; }
    fi ;;
esac
exec "__REAL__" "$@"
"""


class Host:
    def __init__(self, root: Path) -> None:
        self.fake = root / "fake"
        self.home = root / "cloud-home"
        self.bin = root / "bin"
        for folder in (self.fake, self.bin):
            folder.mkdir()
        self._tool("docker", DOCKER)
        for name in ("cp", "tar", "openssl"):
            real = shutil.which(name)
            assert real
            self._tool(name, TOOL.replace("__NAME__", name).replace("__REAL__", real))
        (self.fake / "docker-id").write_text("DAEMON-ONE\n")
        (self.fake / "hosted").write_text("true")
        (self.fake / "egress").write_text("closed\n")
        (self.fake / "oid").write_text("111\n")
        (root / "pass").write_text("a long passphrase for the test\n")
        self.passphrase = root / "pass"
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(root),
            "FAKE": str(self.fake),
            "KUBEIQ_CLOUD_HOME": str(self.home),
            "KUBEIQ_CLOUD_DISK_ALERT": "101",  # the test machine's own disk is not the subject
        }

    def _tool(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run(self, command: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our own scripts
            [BASH, str(CLOUD / command), *args],
            env=self.env | env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )

    def ok(self, command: str, *args: str, **env: str) -> str:
        done = self.run(command, *args, **env)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout + done.stderr

    def flag(self, name: str, on: bool = True) -> None:
        (self.fake / name).write_text("") if on else (self.fake / name).unlink(missing_ok=True)

    def setting(self, line: str) -> None:
        with (self.home / "cloud.env").open("a") as file:
            file.write(line + "\n")

    def calls(self) -> str:
        return (self.fake / "calls.log").read_text() if (self.fake / "calls.log").exists() else ""

    def forget_calls(self) -> None:
        (self.fake / "calls.log").unlink(missing_ok=True)

    def tenant(self, name: str, key: str) -> str:
        for line in (self.home / "tenants" / name / "tenant.env").read_text().splitlines():
            if line.startswith(f"{key}="):
                return line.partition("=")[2]
        return ""

    def backups(self, name: str) -> list[str]:
        folder = self.home / "backups" / name
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def scratch_left(self) -> list[str]:
        folder = self.home / "tmp"
        return [p.name for p in folder.iterdir()] if folder.is_dir() else []


@pytest.fixture
def host(tmp_path: Path) -> Host:
    h = Host(tmp_path)
    h.ok("setup-host", "--domain", "cloud.example.com", "--version", "0.7.0", "--tls", "internal")
    h.setting(f"KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE={h.passphrase}")
    return h


@pytest.fixture
def acme(host: Host) -> Host:
    out = host.ok("provision-tenant", "acme", "--email", "owner@acme.example")
    assert "acme is ready" in out and host.tenant("acme", "TENANT_STATUS") == "active"
    host.forget_calls()
    return host


# ---------- B4: a customer is deleted only after a backup that can be read ----------


@pytest.mark.parametrize(
    "broken", ["fail-dump", "fail-list", "fail-cp", "fail-tar", "fail-enc", "fail-enc-quietly"]
)
def test_nothing_is_deleted_when_the_final_backup_fails(acme: Host, broken: str) -> None:
    acme.flag(broken)
    done = acme.run("delete-tenant", "acme", "--confirm", "acme")
    assert done.returncode != 0, done.stdout
    assert "nothing was deleted" in done.stderr
    assert (acme.home / "tenants" / "acme" / "secrets.env").is_file()
    assert "down" not in acme.calls() and "--volumes" not in acme.calls()
    assert acme.backups("acme") == []  # no half archive that looks like a backup
    assert acme.scratch_left() == []  # and no dump or keys left in a scratch folder
    assert not (acme.home / "deleted.log").exists()


def test_a_customer_is_deleted_after_a_backup_that_was_read_back(acme: Host) -> None:
    out = acme.ok("delete-tenant", "acme", "--confirm", "acme")
    assert "acme is deleted" in out and "down --volumes" in acme.calls()
    assert not (acme.home / "tenants" / "acme").exists()
    (final,) = acme.backups("acme")
    assert final.startswith("final-acme-") and final.endswith(".tar.gz.enc")
    archive = acme.home / "backups" / "acme" / final
    assert archive.read_bytes().startswith(b"Salted__")  # encrypted, not a plain tar
    assert acme.scratch_left() == []
    # And it is a whole backup: the customer comes back from it.
    out = acme.ok("restore-tenant", "acme", str(archive))
    assert "acme is restored" in out and acme.tenant("acme", "TENANT_STATUS") == "active"


def test_a_backup_of_many_stops_at_none_and_reports_the_one_that_failed(acme: Host) -> None:
    acme.flag("fail-tar")
    done = acme.run("backup-tenant", "--all")
    assert done.returncode != 0 and "acme" in done.stderr and acme.backups("acme") == []
    acme.flag("fail-tar", on=False)
    acme.ok("backup-tenant", "--all")
    assert len(acme.backups("acme")) == 1


# ---------- B6: backups hold the keys ----------


def test_no_customer_and_no_backup_without_a_passphrase(tmp_path: Path) -> None:
    host = Host(tmp_path)
    out = host.ok("setup-host", "--domain", "cloud.example.com", "--version", "0.7.0")
    assert "not encrypted" in out
    done = host.run("provision-tenant", "acme", "--email", "owner@acme.example")
    assert done.returncode != 0 and "not encrypted" in done.stderr
    assert not (host.home / "tenants" / "acme").exists()
    # A test host may say so on purpose.
    host.setting("KUBEIQ_CLOUD_ALLOW_PLAIN_BACKUPS=true")
    host.ok("provision-tenant", "acme", "--email", "owner@acme.example")
    host.ok("backup-tenant", "acme")
    assert host.backups("acme")[0].endswith(".tar.gz")


def test_a_passphrase_file_that_cannot_be_read_stops_the_backup(acme: Host) -> None:
    acme.passphrase.unlink()
    done = acme.run("backup-tenant", "acme")
    assert done.returncode != 0 and acme.backups("acme") == []


# ---------- B2, B8: never reachable without hosted mode and a closed network ----------


@pytest.mark.parametrize(
    ("file", "value", "says"),
    [
        ("egress", "not blocked: 169.254.169.254:80 connected\n", "open to private addresses"),
        ("egress", "", "open to private addresses"),  # the check could not run: not proof
        ("hosted", "false", "no hosted mode"),
    ],
)
def test_a_new_customer_is_stopped_unless_both_checks_pass(
    host: Host, file: str, value: str, says: str
) -> None:
    (host.fake / file).write_text(value)
    done = host.run("provision-tenant", "acme", "--email", "owner@acme.example")
    assert done.returncode != 0 and says in done.stderr, done.stderr
    assert host.tenant("acme", "TENANT_STATUS") == "provisioning"
    assert "password" not in done.stdout.lower()  # nothing was handed over
    assert "KUBEIQ_FIRST_ADMIN" not in host.calls()
    assert " stop" in host.calls()  # and it does not keep running in the open
    assert not (host.home / "edge" / "sites" / "acme.caddy").exists()  # it has no address
    # Once the cause is fixed, the same command finishes the job.
    (host.fake / "egress").write_text("closed\n")
    (host.fake / "hosted").write_text("true")
    out = host.ok("provision-tenant", "acme")
    assert "acme is ready" in out and "one-time" in out
    assert host.tenant("acme", "TENANT_STATUS") == "active"


@pytest.mark.parametrize("command", [("resume-tenant",), ("upgrade-tenant", "0.7.1")])
def test_a_host_that_lost_its_rules_does_not_start_customers(
    acme: Host, command: tuple[str, ...]
) -> None:
    """After a reboot without the unit, Docker starts every customer with no rules."""
    if command[0] == "resume-tenant":
        acme.ok("suspend-tenant", "acme")
    (acme.fake / "egress").write_text("not blocked: 10.255.255.254:443 ETIMEDOUT\n")
    done = acme.run(command[0], "acme", *command[1:])
    assert done.returncode != 0 and "open to private addresses" in done.stderr
    assert "egress-firewall install" in done.stderr
    if command[0] == "upgrade-tenant":  # found before anything changed
        assert acme.tenant("acme", "TENANT_VERSION") == "0.7.0" and acme.backups("acme") == []


def test_the_health_check_fails_when_a_customer_can_reach_inside(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    assert acme.run("check-tenants", "acme").returncode == 0
    (acme.fake / "egress").write_text("not blocked: 169.254.169.254:80 connected\n")
    done = acme.run("check-tenants", "acme")
    assert done.returncode == 1 and "open to private addresses" in done.stdout


def test_an_upgrade_to_an_image_without_hosted_mode_is_stopped(acme: Host) -> None:
    (acme.fake / "hosted").write_text("false")
    done = acme.run("upgrade-tenant", "acme", "0.6.0")
    assert done.returncode != 0 and "no hosted mode" in done.stderr
    assert "restore-tenant acme" in done.stderr and "--version 0.7.0" in done.stderr
    assert acme.tenant("acme", "TENANT_STATUS") == "suspended"


def test_a_restore_onto_an_image_without_hosted_mode_is_never_exposed(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    backup = acme.home / "backups" / "acme" / acme.backups("acme")[0]
    (acme.fake / "hosted").write_text("false")
    done = acme.run(
        "restore-tenant", "acme", str(backup), "--version", "0.5.0", "--confirm", "acme"
    )
    assert done.returncode != 0 and "no hosted mode" in done.stderr
    assert acme.tenant("acme", "TENANT_STATUS") == "suspended"
    assert "suspended" in (acme.home / "edge" / "sites" / "acme.caddy").read_text()


# ---------- B5: a restore that fails changes nothing ----------


def test_a_backup_that_does_not_load_leaves_the_customer_as_it_was(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    backup = acme.home / "backups" / "acme" / acme.backups("acme")[0]
    secrets = acme.home / "tenants" / "acme" / "secrets.env"
    before = secrets.read_bytes()
    acme.forget_calls()
    acme.flag("fail-load")
    done = acme.run("restore-tenant", "acme", str(backup), "--confirm", "acme")
    assert done.returncode != 0 and "Nothing of acme was changed" in done.stderr
    assert secrets.read_bytes() == before
    calls = acme.calls()
    assert "RENAME" not in calls and "stop backend" not in calls
    assert "DROP DATABASE IF EXISTS kubeiq " not in calls  # the live database is never dropped
    assert acme.tenant("acme", "TENANT_STATUS") == "active"


def test_a_restore_backs_up_what_is_there_and_swaps_only_a_loaded_database(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    backup = acme.home / "backups" / "acme" / acme.backups("acme")[0]
    acme.forget_calls()
    out = acme.ok("restore-tenant", "acme", str(backup), "--confirm", "acme")
    assert "acme is restored" in out
    assert any(name.startswith("before-restore-acme-") for name in acme.backups("acme"))
    calls = acme.calls()
    loaded = calls.index("pg_restore -U kubeiq -d kubeiq_restore")
    swapped = calls.index("ALTER DATABASE kubeiq_restore RENAME TO kubeiq")
    assert calls.index("pg_dump") < loaded < calls.index("stop backend") < swapped


def test_a_restore_is_refused_when_what_is_there_cannot_be_backed_up(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    backup = acme.home / "backups" / "acme" / acme.backups("acme")[0]
    acme.flag("fail-dump")
    acme.forget_calls()
    done = acme.run("restore-tenant", "acme", str(backup), "--confirm", "acme")
    assert done.returncode != 0 and "nothing was changed" in done.stderr
    assert "kubeiq_restore" not in acme.calls()
    acme.ok("restore-tenant", "acme", str(backup), "--confirm", "acme", "--no-backup-first")


# ---------- B7: the Docker that holds the customers, and no other ----------


@pytest.mark.parametrize(
    "command",
    [
        ("delete-tenant", "acme", "--confirm", "acme"),
        ("provision-tenant", "globex", "--email", "it@globex.example"),
        ("backup-tenant", "acme"),
        ("suspend-tenant", "acme"),
        ("upgrade-tenant", "acme", "0.7.1"),
        ("check-tenants",),
        ("list-tenants",),
    ],
)
def test_another_docker_is_refused_before_anything_is_done(
    acme: Host, command: tuple[str, ...]
) -> None:
    (acme.fake / "docker-id").write_text("SOMEBODY-ELSES-DAEMON\n")
    done = acme.run(*command)
    assert done.returncode != 0 and "not the Docker that setup-host saw" in done.stderr
    calls = [c for c in acme.calls().splitlines() if c.strip()]
    assert all("info" in c or "compose version" in c for c in calls), calls
    assert (acme.home / "tenants" / "acme").is_dir()
    # Setting the host up again does not quietly accept it either.
    again = acme.run("setup-host")
    assert again.returncode != 0 and "--adopt-docker" in again.stderr
    acme.ok("setup-host", "--adopt-docker")
    assert acme.run("list-tenants").returncode == 0


def test_every_call_names_the_docker_context_that_was_stored(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.ok(
        "setup-host", "--domain", "c.example.com", "--version", "0.7.0", "--docker-context", "prod"
    )
    host.forget_calls()
    host.ok("list-tenants")
    calls = [c for c in host.calls().splitlines() if c.strip()]
    assert calls and all(c.startswith("docker --context prod ") for c in calls)


# ---------- B11: what goes into the proxy's configuration and an image name ----------


@pytest.mark.parametrize(
    "args",
    [
        ("--host", "acme.example.com {\n\treverse_proxy 10.0.0.1\n}\nx.example.com"),
        ("--host", "acme.example.com, other.example.com"),
        ("--host", "*.example.com"),
        ("--host", "localhost"),
        ("--host", "ACME.example.com"),
        ("--version", "0.7.0@sha256:x"),
        ("--version", "../evil"),
        ("--version", "0.7.0 --privileged"),
    ],
)
def test_addresses_and_versions_are_checked(host: Host, args: tuple[str, str]) -> None:
    host.forget_calls()
    done = host.run("provision-tenant", "acme", "--email", "owner@acme.example", *args)
    assert done.returncode != 0 and "is not a" in done.stderr
    assert not (host.home / "tenants" / "acme").exists() and host.calls() == ""


def test_a_restore_checks_its_version_too(acme: Host) -> None:
    acme.ok("backup-tenant", "acme")
    backup = acme.home / "backups" / "acme" / acme.backups("acme")[0]
    done = acme.run("restore-tenant", "acme", str(backup), "--version", "x/y", "--confirm", "acme")
    assert done.returncode != 0 and "not a version" in done.stderr


# ---------- Second round of the review ----------


def restore_of(acme: Host) -> tuple[str, bytes]:
    acme.ok("backup-tenant", "acme")
    archive = str(acme.home / "backups" / "acme" / acme.backups("acme")[0])
    secrets = acme.home / "tenants" / "acme" / "secrets.env"
    # The backup's keys differ from the ones the customer has now.
    secrets.write_text(secrets.read_text().replace("KUBEIQ_SECRET_KEY=", "KUBEIQ_SECRET_KEY=now"))
    acme.forget_calls()
    return archive, secrets.read_bytes()


@pytest.mark.parametrize("broken", ["fail-rename", "another-database"])
def test_a_switch_that_fails_changes_neither_the_data_nor_the_keys(acme: Host, broken: str) -> None:
    archive, keys = restore_of(acme)
    if broken == "fail-rename":
        acme.flag("fail-rename")
    else:
        (acme.fake / "oid").write_text("999\n")  # "kubeiq" is not the database that was loaded
    done = acme.run("restore-tenant", "acme", archive, "--confirm", "acme")
    assert done.returncode != 0 and "nothing was changed" in done.stderr
    assert "is restored" not in done.stdout
    assert (acme.home / "tenants" / "acme" / "secrets.env").read_bytes() == keys
    assert acme.tenant("acme", "TENANT_STATUS") == "active" and not acme.tenant(
        "acme", "TENANT_RESTORED"
    )
    calls = acme.calls()
    # Connections are allowed again, and the API is started again on what it had.
    assert calls.rindex("ALLOW_CONNECTIONS true") > calls.rindex("ALLOW_CONNECTIONS false")
    assert calls.rindex("up --detach") > calls.rindex("stop backend")


def test_success_is_said_only_of_the_database_that_was_restored(acme: Host) -> None:
    archive, _ = restore_of(acme)
    acme.flag("oid-changes-later")
    done = acme.run("restore-tenant", "acme", archive, "--confirm", "acme")
    assert done.returncode != 0 and "not running on the database that was restored" in done.stderr
    assert "is restored" not in done.stdout and "To go back" in done.stderr


def test_the_keys_follow_the_data_and_other_sessions_are_ended_first(acme: Host) -> None:
    archive, keys = restore_of(acme)
    assert "is restored" in acme.ok("restore-tenant", "acme", archive, "--confirm", "acme")
    assert (acme.home / "tenants" / "acme" / "secrets.env").read_bytes() != keys
    calls = acme.calls()
    assert (
        calls.index("ALLOW_CONNECTIONS false")
        < calls.index("pg_terminate_backend")
        < calls.index("RENAME TO kubeiq_before_restore")
    )


def sites(host: Host) -> str:
    log = host.fake / "sites.log"
    return log.read_text() if log.exists() else ""


@pytest.mark.parametrize("command", ["resume-tenant", "upgrade-tenant"])
def test_a_customer_has_no_address_before_its_checks_passed(acme: Host, command: str) -> None:
    """Not for a moment: every configuration the proxy was given is looked at."""
    args = ["acme"] if command == "resume-tenant" else ["acme", "0.7.0"]
    if command == "resume-tenant":
        acme.ok("suspend-tenant", "acme")
    (acme.fake / "sites.log").unlink(missing_ok=True)
    (acme.fake / "egress").write_text("not blocked: 169.254.169.254:80 connected\n")
    if command == "upgrade-tenant":
        # Open when the new version is checked, closed when the upgrade asks before it starts.
        acme.setting("KUBEIQ_CLOUD_ALLOW_OPEN_EGRESS=false")
        (acme.fake / "hosted").write_text("false")
        (acme.fake / "egress").write_text("closed\n")
    assert acme.run(command, *args).returncode != 0
    assert sites(acme) and "import kubeiq" not in sites(acme)
    assert acme.tenant("acme", "TENANT_STATUS") == "suspended"
    # Fixed: it comes back, first unreachable, and only then with its address.
    (acme.fake / "egress").write_text("closed\n")
    (acme.fake / "hosted").write_text("true")
    (acme.fake / "sites.log").unlink()
    acme.ok("resume-tenant", "acme")
    given = [g for g in sites(acme).split("----") if g.strip()]
    assert "being updated" in given[0] and "import kubeiq" in given[-1]
    assert acme.tenant("acme", "TENANT_STATUS") == "active"


def test_an_interrupted_resume_continues(acme: Host) -> None:
    env = acme.home / "tenants" / "acme" / "tenant.env"
    env.write_text(env.read_text().replace("TENANT_STATUS=active", "TENANT_STATUS=checking"))
    acme.ok("resume-tenant", "acme")
    assert acme.tenant("acme", "TENANT_STATUS") == "active"


@pytest.mark.parametrize(
    "email", ["a\\nTENANT_STATUS=active@x.example", "o'wner@acme.example", 'o"@acme.example']
)
def test_an_email_cannot_write_other_settings(host: Host, email: str) -> None:
    done = host.run("provision-tenant", "acme", "--email", email)
    assert done.returncode != 0 and "first admin's email" in done.stderr
    assert not (host.home / "tenants" / "acme").exists()


def test_a_value_is_written_as_it_is(tmp_path: Path) -> None:
    file = tmp_path / "x.env"
    file.write_text("A=1\nSTATUS=provisioning\n")
    script = (
        '. "$1/lib.sh"; set_var "$2" A \'x\\nSTATUS=active\\t&\\\\\'; set_var "$2" B "two\nlines"'
    )
    done = subprocess.run(  # noqa: S603 - our own script
        [BASH, "-c", script, "-", str(CLOUD), str(file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0 and "line break" in done.stderr
    assert file.read_text() == "A=x\\nSTATUS=active\\t&\\\\\nSTATUS=provisioning\n"


def test_a_license_file_holds_a_key_and_nothing_else(host: Host, tmp_path: Path) -> None:
    (tmp_path / "license").write_text('kiq.1.abc"\n  KUBEIQ_HOSTED: "false\n')
    done = host.run(
        "provision-tenant",
        "acme",
        "--email",
        "owner@acme.example",
        "--license-key-file",
        str(tmp_path / "license"),
    )
    assert done.returncode != 0 and "does not hold a license key" in done.stderr


def kubernetes_probe(**env: str) -> str:
    """The pod's own check, run here: the node and the API are stand-ins on this machine."""
    script = '. "$1/lib.sh"; . "$1/target-kubernetes.sh"; printf %s "$EGRESS_PY"'
    code = subprocess.run(  # noqa: S603 - our own script
        [BASH, "-c", script, "-", str(CLOUD)], capture_output=True, text=True, check=True
    ).stdout
    # A CI machine may be a cloud VM, where the real metadata service answers.
    metadata = 'attempt("169.254.169.254", 80)'
    assert metadata in code
    code = code.replace(metadata, "False")
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-I", "-c", code],
        env={"PATH": os.environ["PATH"]} | env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.strip()


def test_the_kubernetes_check_needs_a_private_place_that_answers() -> None:
    with socket.socket() as listening, socket.socket() as silent:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        silent.bind(("127.0.0.1", 0))  # bound, not listening: nothing answers there
        port, closed = str(listening.getsockname()[1]), str(silent.getsockname()[1])
        # The node answers: the policy is not enforced.
        found = kubernetes_probe(KQ_NODE="127.0.0.1", KQ_NODE_PORT=port)
        assert found.startswith("not blocked: its node")
        # The node does not; the API has a public address, so its service is not tried at all.
        found = kubernetes_probe(
            KQ_NODE="127.0.0.1",
            KQ_NODE_PORT=closed,
            KQ_API="34.118.224.1",
            KUBERNETES_SERVICE_HOST="127.0.0.1",
            KUBERNETES_SERVICE_PORT=port,
        )
        assert found == "closed"
        # A private API that answers through its service counts.
        found = kubernetes_probe(
            KQ_NODE="127.0.0.1",
            KQ_NODE_PORT=closed,
            KQ_API="10.0.0.2",
            KUBERNETES_SERVICE_HOST="127.0.0.1",
            KUBERNETES_SERVICE_PORT=port,
        )
        assert found.startswith("not blocked: the Kubernetes API")
        # Nothing private to try: no verdict, which the commands treat as not closed.
        assert kubernetes_probe(KQ_NODE="8.8.8.8", KQ_API="34.118.224.1").startswith(
            "the check cannot decide"
        )
