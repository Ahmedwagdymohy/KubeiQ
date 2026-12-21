"""Validate kubeconfig files before they are saved."""

import copy
from typing import Any

import yaml

FLATTEN_HINT = "kubectl config view --minify --flatten --context=<context>"
CONNECT_HINT = "Create a read-only kubeconfig with the connect command shown under Add Cluster"
PLUGIN_FIELDS = ("exec", "auth-provider")
USER_FILE_FIELDS = ("client-certificate", "client-key", "tokenFile", "token-file")


class InvalidKubeconfigError(ValueError):
    pass


def inspect(
    content: str, *, strict: bool = False
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Return (config, context names, warnings). Raises InvalidKubeconfigError.

    ``strict`` is for files arriving from outside (upload, connect): login plugins and file
    references are refused instead of reported.
    """
    try:
        config = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise InvalidKubeconfigError(f"Not valid YAML: {str(exc).splitlines()[0]}") from exc
    if not isinstance(config, dict) or config.get("kind", "Config") != "Config":
        raise InvalidKubeconfigError("Not a kubeconfig file (kind: Config)")
    contexts = [c.get("name") for c in config.get("contexts") or [] if c.get("name")]
    if not contexts:
        raise InvalidKubeconfigError("The file has no contexts")

    warnings: list[str] = []
    for user in config.get("users") or []:
        auth = (user.get("user") or {}) if isinstance(user, dict) else {}
        name = user.get("name", "user") if isinstance(user, dict) else "user"
        if auth.get("exec"):
            command = str((auth["exec"] or {}).get("command", "a CLI")).rsplit("/", 1)[-1]
            problem = (
                f"User {name} logs in by running '{command}'. KubeiQ never runs commands from "
                f"a kubeconfig. {CONNECT_HINT}"
            )
            if strict:
                raise InvalidKubeconfigError(problem)
            warnings.append(problem)
        if auth.get("auth-provider"):
            problem = (
                f"User {name} uses an auth-provider plugin, which KubeiQ does not run. "
                f"{CONNECT_HINT}"
            )
            if strict:
                raise InvalidKubeconfigError(problem)
            warnings.append(problem)
        for field in USER_FILE_FIELDS:
            if auth.get(field):
                problem = f"User {name} points to a file ({field}). Embed it with: {FLATTEN_HINT}"
                if strict:
                    raise InvalidKubeconfigError(problem)
                warnings.append(problem)
    for cluster in config.get("clusters") or []:
        if (cluster.get("cluster") or {}).get("certificate-authority"):
            problem = (
                f"Cluster {cluster.get('name')} points to a CA file. Embed it with: {FLATTEN_HINT}"
            )
            if strict:
                raise InvalidKubeconfigError(problem)
            warnings.append(problem)
    return config, contexts, warnings


def sanitize(config: dict[str, Any]) -> dict[str, Any]:
    """A copy that is safe to hand to the Kubernetes client.

    The client runs ``exec`` and ``auth-provider`` plugins and reads the files a kubeconfig
    names. For a file that came from outside, that is command execution and file disclosure
    on the KubeiQ server, so those fields never reach the client.
    """
    clean = copy.deepcopy(config)
    for user in clean.get("users") or []:
        auth = user.get("user") if isinstance(user, dict) else None
        if isinstance(auth, dict):
            for field in (*PLUGIN_FIELDS, *USER_FILE_FIELDS):
                auth.pop(field, None)
    for cluster in clean.get("clusters") or []:
        details = cluster.get("cluster") if isinstance(cluster, dict) else None
        if isinstance(details, dict):
            details.pop("certificate-authority", None)
    return clean
