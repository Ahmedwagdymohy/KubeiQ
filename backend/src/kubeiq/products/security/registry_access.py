"""Hand registry credentials to Trivy for one scan, and to nothing else (ADR 0032).

Trivy asks a Docker credential helper, a small script in the scan's own folder, and only for the
hosts named in ``config.json``. Each answer is in Trivy's environment: never on a disk, on a
command line or in a log, and a registry that redirects elsewhere does not take it along.
(``TRIVY_USERNAME`` would be sent to every registry in the cluster's image names.)
"""

import base64
import json
import os
import re
from pathlib import Path

from kubeiq.settings.registries import DOCKER_HUB, Credential

_HELPER = "docker-credential-kubeiq"
_SAFE = re.compile(r"^[a-z0-9.:/-]+$")
MASK = "[REDACTED]"


def docker_key(host: str) -> str:
    """The name image tools look a registry up by."""
    return "https://index.docker.io/v1/" if host == DOCKER_HUB else host


def prepare(credentials: list[Credential], folder: Path) -> dict[str, str]:
    """Write the helper into ``folder`` (no secrets in it) and return the environment to add."""
    if not credentials:
        return {}
    config, bin_dir = folder / "docker", folder / "bin"
    config.mkdir(mode=0o700)
    bin_dir.mkdir(mode=0o700)
    env = {"DOCKER_CONFIG": str(config)}
    cases, helpers = [], {}
    for i, credential in enumerate(credentials):
        key = docker_key(credential.host)
        if not _SAFE.match(key):  # it goes into a script; hosts were checked when saved
            continue
        env[f"KUBEIQ_REGISTRY_{i}"] = json.dumps(
            {
                "ServerURL": key,
                "Username": credential.username,
                "Secret": credential.password.get_secret_value(),
            }
        )
        helpers[key] = "kubeiq"
        cases.append(f"  '{key}') printf '%s' \"$KUBEIQ_REGISTRY_{i}\" ;;")
    script = "\n".join(
        [
            "#!/bin/sh",
            '[ "$1" = get ] || exit 1',
            "read -r host",
            'case "$host" in',
            *cases,
            "  *) echo 'credentials not found in native keychain'; exit 1 ;;",
            "esac",
            "",
        ]
    )
    helper = bin_dir / _HELPER
    helper.write_text(script)
    os.chmod(helper, 0o700)
    (config / "config.json").write_text(json.dumps({"credHelpers": helpers}))
    return env | {"PATH": f"{bin_dir}:/usr/bin:/bin"}


def arguments(credentials: list[Credential]) -> list[str]:
    """Trivy's own database is on ghcr.io too: with credentials for that host saved for images,
    take the database from its other home only, so they are not used for anything else."""
    if not any(c.host == "ghcr.io" for c in credentials):
        return []
    return [
        "--db-repository",
        "mirror.gcr.io/aquasec/trivy-db:2",
        "--java-db-repository",
        "mirror.gcr.io/aquasec/trivy-java-db:1",
    ]


def scrub(text: str, credentials: list[Credential]) -> str:
    """What a scanner logged, without any form of the passwords it was given."""
    for credential in credentials:
        password = credential.password.get_secret_value()
        pair = f"{credential.username}:{password}"
        forms = {
            password,
            json.dumps(password)[1:-1],
            *(base64.b64encode(t.encode()).decode() for t in (password, pair)),
            *(base64.urlsafe_b64encode(t.encode()).decode() for t in (password, pair)),
        }
        for form in sorted(forms, key=len, reverse=True):
            text = text.replace(form, MASK)
    return text
