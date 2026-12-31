"""Which commands written by a model a person may be shown to copy (ADR 0040).

An allowlist, not a list of bad things: a command is kept only when every word of it is
something a fix or a check needs. The reader will paste it into their own shell, with their own
rights in the cluster, so the bar is "this could not be turned against them by a log line".

- Only ``kubectl`` (and a few read-only ``helm`` verbs plus ``rollback``), joined by ``&&``.
- Only the verbs below. No ``exec``, ``debug``, ``cp``, ``run``, ``attach``, ``proxy``,
  ``port-forward``, ``config`` or ``replace``; ``create`` only for a few plain kinds, never a
  binding or a role; ``delete`` never for a namespace, a node or another cluster-wide kind, and
  never ``--all``.
- Only the flags below. Nothing that says which cluster or who (``--server``, ``--token``,
  ``--kubeconfig``, ``--as``, ``--context``, ...), nothing that reads a local file into the
  cluster (``--from-file``), no ``--`` and what follows it.
- ``-f`` names a local file: never an address, never standard input.
- No ``$``, backtick or backslash outside single quotes; no redirection, substitution,
  background job, ``;`` or ``||``.
- After a pipe only ``grep``, ``head``, ``tail``, ``wc``, ``cut`` and ``uniq``, with no file.
- An address (``https://...``) only when the evidence showed it.

Commands built by the rules (``detectors/commands.py``) never pass through here: they are made
from the cluster's own values by code, not written by a model.
"""

import re

_URL = re.compile(r"""\b(?:https?|ftp|wss?)://[^\s"'<>)\]}]+""", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"<[a-z][a-z0-9-]*>")  # <database-url>: a value the reader fills in
_HOSTLIKE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?/", re.IGNORECASE)
# Outside quotes a word may hold these and nothing else. No $ ` \ > < & ( ) ; ! # or newline.
_BARE = re.compile(r"^[A-Za-z0-9_./:=,@%+\-\[\]{}*?~^]+$")
_DOUBLE_REFUSED = set("$`\\\n")

Words = list[str]

# kubectl verb -> flags it may carry, beyond the common ones. A flag ending in "=" takes a value.
_COMMON = {
    "-n=", "--namespace=", "-A", "--all-namespaces", "-l=", "--selector=", "-o=", "--output=",
    "--field-selector=", "--no-headers", "--show-labels", "--show-kind", "--sort-by=",
    "--timeout=", "--ignore-not-found", "-h", "--help", "--dry-run=", "--request-timeout=",
}  # fmt: skip
_FILE = {"-f=", "--filename=", "-R", "--recursive"}
_VERBS: dict[str, set[str]] = {
    "get": {"-w", "--watch", "--show-managed-fields", "--chunk-size=", "--subresource="},
    "describe": {"--show-events"},
    "logs": {
        "-c=", "--container=", "-p", "--previous", "--tail=", "--since=", "--since-time=",
        "--timestamps", "--all-containers", "--prefix", "-f", "--follow", "--limit-bytes=",
        "--max-log-requests=", "--ignore-errors", "--pod-running-timeout=",
    },
    "top": {"--containers", "--sum"},
    "events": {"--for=", "--types="},
    "explain": {"--recursive", "--api-version="},
    "api-resources": {"--api-group=", "--namespaced", "--verbs="},
    "api-versions": set(),
    "version": set(),
    "wait": {"--for=", "--all"} | _FILE,
    "auth": set(),
    "diff": _FILE | {"--server-side"},
    "rollout": {"--to-revision=", "--revision=", "-w", "--watch"},
    "scale": {"--replicas=", "--current-replicas="},
    "autoscale": {"--min=", "--max=", "--cpu-percent=", "--name="},
    "set": {
        "-c=", "--containers=", "--limits=", "--requests=", "--all", "--overwrite", "--list",
        "--from=", "--keys=", "--prefix=",
    },
    "patch": {"-p=", "--patch=", "--type=", "--subresource="},
    "annotate": {"--overwrite", "--all"},
    "label": {"--overwrite", "--all"},
    "taint": {"--overwrite"},
    "cordon": set(),
    "uncordon": set(),
    "drain": {
        "--ignore-daemonsets", "--delete-emptydir-data", "--force", "--grace-period=",
        "--disable-eviction",
    },
    "edit": set(),
    "apply": _FILE | {"--server-side", "--field-manager=", "--force-conflicts", "--prune"},
    "delete": _FILE | {"--grace-period=", "--force", "--cascade=", "--wait", "--now"},
    "create": {
        "--from-literal=", "--from=", "--image=", "--type=", "--docker-server=",
        "--docker-username=", "--docker-password=", "--docker-email=", "--hard=",
        "--min-available=", "--max-unavailable=", "--selector=", "--schedule=",
    } | _FILE,
}  # fmt: skip
_ROLLOUT = {"status", "history", "undo", "restart", "pause", "resume"}
_SET = {"image", "env", "resources"}
_AUTH = {"can-i", "whoami"}
_CREATE = {
    "configmap", "cm", "secret", "job", "namespace", "ns", "serviceaccount", "sa",
    "poddisruptionbudget", "pdb", "quota", "resourcequota",
}  # fmt: skip
# Kinds that are not one namespace's to lose.
_NEVER_DELETED = {
    "ns", "namespace", "namespaces", "no", "node", "nodes", "pv", "persistentvolume",
    "persistentvolumes", "crd", "crds", "customresourcedefinition", "customresourcedefinitions",
    "clusterrole", "clusterroles", "clusterrolebinding", "clusterrolebindings", "apiservice",
    "apiservices", "sc", "storageclass", "storageclasses", "all",
    "validatingwebhookconfiguration", "validatingwebhookconfigurations",
    "mutatingwebhookconfiguration", "mutatingwebhookconfigurations",
}  # fmt: skip
_HELM: dict[str, set[str]] = {
    "status": {"--revision=", "--show-resources"},
    "history": {"--max="},
    "list": {"-a", "--all", "-q", "--short", "--failed", "--pending", "--deployed"},
    "get": {"--revision=", "-a", "--all"},
    "rollback": {"--wait", "--cleanup-on-fail"},
}
_HELM_COMMON = {"-n=", "--namespace=", "-A", "--all-namespaces", "-o=", "--output=", "--timeout="}
_HELM_GET = {"values", "manifest", "notes", "hooks", "all", "metadata"}
# filter -> flags that take a value. Any other dash word is a switch; no file is ever named.
_FILTERS: dict[str, set[str]] = {
    "grep": {"-e", "-m", "-A", "-B", "-C", "--max-count", "--regexp", "--context"},
    "head": {"-n", "-c", "--lines", "--bytes"},
    "tail": {"-n", "-c", "--lines", "--bytes"},
    "wc": set(),
    "cut": {"-d", "-f", "-c", "-b", "--delimiter", "--fields", "--characters"},
    "uniq": {"-f", "-s", "-w"},
}
_GREP_REFUSED = {"-f", "--file", "-r", "-R", "--recursive", "-d", "--directories", "--devices"}


class _Refused(Exception):  # noqa: N818 - internal, never leaves this module
    pass


def _split(command: str) -> list[Words | str]:
    """The command as lists of words with the operators ``|`` and ``&&`` between them. Raises
    for anything a shell would do something with."""
    parts: list[Words | str] = []
    words: Words = []
    word: list[str] | None = None
    i, n = 0, len(command)

    def end_word() -> None:
        nonlocal word
        if word is not None:
            words.append("".join(word))
            word = None

    def end_part(operator: str) -> None:
        nonlocal words
        end_word()
        if not words:
            raise _Refused
        parts.extend([words, operator])
        words = []

    while i < n:
        char = command[i]
        if char == "'":
            close = command.find("'", i + 1)
            if close < 0:
                raise _Refused
            word = (word or []) + [command[i + 1 : close]]
            i = close + 1
        elif char == '"':
            close = command.find('"', i + 1)
            if close < 0 or _DOUBLE_REFUSED & set(command[i + 1 : close]):
                raise _Refused
            word = (word or []) + [command[i + 1 : close]]
            i = close + 1
        elif char in " \t":
            end_word()
            i += 1
        elif command.startswith("&&", i):
            end_part("&&")
            i += 2
        elif char == "|" and not command.startswith("||", i):
            end_part("|")
            i += 1
        elif _BARE.match(char):
            word = (word or []) + [char]
            i += 1
        else:
            raise _Refused
    end_word()
    if not words:
        raise _Refused
    parts.append(words)
    return parts


def _flags(words: Words, allowed: set[str]) -> Words:
    """The words that are not flags. Raises for a flag that is not allowed here, or ``--``.
    In ``allowed`` a flag ending in ``=`` takes a value, as ``--flag=value`` or the next word."""
    plain: Words = []
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word == "--" or word == "-":
            raise _Refused
        if not word.startswith("-"):
            plain.append(word)
            continue
        name, equals, value = word.partition("=")
        if name in allowed and (not equals or value in ("true", "false")):
            continue
        if name + "=" not in allowed:
            raise _Refused
        if not equals:
            if i >= len(words):
                raise _Refused
            value = words[i]
            i += 1
        if name in ("-f", "--filename"):
            _local_file(value)
    return plain


def _local_file(value: str) -> None:
    if not value or value == "-" or "://" in value or _HOSTLIKE.match(value):
        raise _Refused


def _kind(word: str) -> str:
    return word.split("/", 1)[0].split(".", 1)[0].lower()


def _kubectl(words: Words) -> None:
    # "kubectl -n shop get pods": the namespace may come first. Any other flag before the verb
    # is one that chooses the cluster or the user.
    first: Words = []
    while words and words[0].startswith("-"):
        take = 1 if words[0].startswith("--namespace=") else 2
        if take == 2 and words[0] not in ("-n", "--namespace"):
            raise _Refused
        first, words = first + words[:take], words[take:]
    if not words or words[0] not in _VERBS:
        raise _Refused
    verb, rest = words[0], words[1:] + first
    plain = _flags(rest, _COMMON | _VERBS[verb])
    sub = plain[0] if plain else ""
    if verb == "rollout" and sub not in _ROLLOUT:
        raise _Refused
    if verb == "set" and sub not in _SET:
        raise _Refused
    if verb == "auth" and sub not in _AUTH:
        raise _Refused
    if verb == "create":
        has_file = any(w.split("=")[0] in ("-f", "--filename") for w in rest)
        if not has_file and _kind(sub) not in _CREATE:
            raise _Refused
    if verb == "delete":
        dashed = {w.split("=")[0] for w in rest if w.startswith("-")}
        if dashed & {"--all", "-A", "--all-namespaces"}:
            raise _Refused
        kinds = {_kind(k) for word in plain[:1] for k in word.split(",")}
        if kinds & _NEVER_DELETED:
            raise _Refused
        has_file = bool(dashed & {"-f", "--filename"})
        named = len(plain) >= 2 or (len(plain) == 1 and "/" in plain[0])
        if not has_file and not named and not dashed & {"-l", "--selector"}:
            raise _Refused


def _helm(words: Words) -> None:
    if not words or words[0] not in _HELM:
        raise _Refused
    plain = _flags(words[1:], _HELM_COMMON | _HELM[words[0]])
    if words[0] == "get" and (not plain or plain[0] not in _HELM_GET):
        raise _Refused


def _filter(words: Words) -> None:
    name, rest = words[0], words[1:]
    if name not in _FILTERS:
        raise _Refused
    takes_value = _FILTERS[name]
    plain = 0
    i = 0
    while i < len(rest):
        word = rest[i]
        i += 1
        if word in ("-", "--"):
            raise _Refused
        if word.startswith("-") and len(word) > 1:
            flag = word.split("=", 1)[0]
            if name == "grep" and (flag in _GREP_REFUSED or flag.startswith("--include")):
                raise _Refused
            if flag.startswith("--") and flag not in takes_value and "=" in word:
                raise _Refused  # --compress-program=sh and its like
            if flag in takes_value and "=" not in word:
                i += 1  # its value
            continue
        plain += 1
    # grep takes its pattern; nothing takes a file to read or to write.
    if plain > (1 if name == "grep" else 0):
        raise _Refused


def safe(command: str, known_text: str) -> bool:
    """May this command, written by a model, be shown to a person to copy?"""
    if any(url.rstrip(".,;:!?") not in known_text for url in _URL.findall(command)):
        return False
    try:
        parts = _split(_PLACEHOLDER.sub("PLACEHOLDER", command))
        after = "&&"
        for part in parts:
            if isinstance(part, str):
                after = part
                continue
            if after == "|":
                _filter(part)
            elif part[0] == "kubectl":
                _kubectl(part[1:])
            elif part[0] == "helm":
                _helm(part[1:])
            else:
                raise _Refused
    except _Refused:
        return False
    return True
