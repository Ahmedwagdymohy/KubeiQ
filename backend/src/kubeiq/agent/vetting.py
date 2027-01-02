"""Which commands written by a model a person may be shown to copy (ADR 0040).

A grammar, not a list of bad things: a command is kept only when it is a sentence of the small
language below. The reader will paste it into their own shell, with their own rights in the
cluster, so the bar is "this could not be turned against them by a log line".

**Words.** Outside quotes a word is letters, digits and ``_ . / : = , @ % + -``, and nothing
else: no ``{ }`` (brace expansion), no ``* ? [ ]`` (file names), no ``~``, no ``$``, backtick,
backslash, ``< > & ( ) ; ! #`` or newline, and no ``=`` at its start (zsh reads ``=name`` as a
path). Single quotes hold anything; double quotes anything but ``$``, backtick, backslash,
``!`` and newline. So what this module reads as the words of a command is what every shell
makes of it. A placeholder (``<database-url>``, a value the reader fills in) is a whole word,
or the end of a word right after ``=``, and the command is shown with it in single quotes
(``A='<database-url>'``): unquoted, a shell reads ``<name> word`` as "read the file name,
write the file word".

**Sentences.** ``kubectl VERB ...`` or ``helm VERB ...``, joined by ``&&``; after ``|`` only
``grep``, ``head``, ``tail``, ``wc``, ``cut`` and ``uniq``, reading no file.

**kubectl.** Each verb has the flags it may carry and the kinds it may name (``_GRAMMAR``):

- Reading (``get``, ``describe``, ``logs``, ``top``, ``events``, ``explain``, ``wait``,
  ``diff``, ``auth can-i``, ...) may name any kind.
- Changing (``patch``, ``edit``, ``label``, ``annotate``, ``set``, ``scale``, ``autoscale``,
  ``rollout``) names one object of a namespace's own kinds (``_OWN``): never a namespace, a
  node, a role or a binding, a CRD, a webhook or anything else that is the cluster's. Never
  ``--all``.
- ``create`` makes a ConfigMap, Secret, Job, PodDisruptionBudget, quota or ServiceAccount, or
  takes a local file.
- ``delete`` names objects of ``_DELETED`` kinds, every one of them checked, by name, by local
  file, or by a selector made of ``key=value`` only. Never ``--all`` and never a PVC or Secret.
- ``cordon``, ``uncordon``, ``drain`` and ``taint`` name nodes: they are what a node problem
  needs.
- An image (``--image``, ``set image``, or in a patch) only when the evidence showed it.
- ``-f`` names a YAML or JSON file by a relative path: never an address, standard input, a
  directory or a path that leaves the folder. ``-o`` is a format or a template written in the
  command, never one read from a file.
- Nothing that says which cluster or who (``--server``, ``--token``, ``--kubeconfig``,
  ``--as``, ``--context``, ...): those are in no verb's flags.

**Secret values** are never printed: a command that names Secrets may list or describe them, but
not with an ``-o`` that shows their data, not with ``edit``, and ``set env`` never lists what it
read from one.

**helm** only reads: ``status``, ``history``, ``list``, and ``get notes|metadata``. Not ``get
values``, ``manifest`` or ``hooks``, nor ``status -o yaml`` (they hold secrets), and not
``rollback`` (a change).

An address (``https://...``) is kept only when the evidence showed it.

Commands built by the rules (``detectors/commands.py``) never pass through here: they are made
from the cluster's own values by code, not written by a model.
"""

import re
from dataclasses import dataclass

_URL = re.compile(r"""\b(?:https?|ftp|wss?)://[^\s"'<>)\]}]+""", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"<[a-z][a-z0-9-]*>")  # <database-url>: a value the reader fills in
_MANIFEST = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:ya?ml|json)$")
# -o: a format, or a template written in the command itself. Never one read from a file.
_OUTPUT = re.compile(
    r"^(?:yaml|json|wide|name|(?:jsonpath|jsonpath-as-json|custom-columns|go-template)=.+)$", re.S
)
_HELM_OUTPUT = {"table", "json", "yaml"}
_HOSTLIKE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?/", re.IGNORECASE)
# Outside quotes a word holds these and nothing else.
_BARE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./:=,@%+-")
_DOUBLE_REFUSED = set("$`\\\n!")
_NAME = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._:-]*|<[a-z][a-z0-9-]*>)$")
_PAIR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*(=[A-Za-z0-9._:/@<>-]*|-)$")  # key=value, key-
_TAINT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*(=[A-Za-z0-9._-]*)?(:[A-Za-z]+)?-?$")
_SELECTOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*==?[A-Za-z0-9._-]+$")
_IMAGE_IN_PATCH = re.compile(r"""image["']?\s*[:=]\s*["']?([^\s"',}\]]+)""", re.IGNORECASE)
_VALUE_IN_PATCH = re.compile(r"""["']value["']\s*:\s*["']([^"']+)""", re.IGNORECASE)

Words = list[str]


def _kinds(*names: str) -> dict[str, str]:
    """``"deployment deployments deploy"`` -> every spelling to the first one."""
    return {spelling: group.split()[0] for group in names for spelling in group.split()}


# A namespace's own kinds: what a fix may change.
_OWN = _kinds(
    "pod pods po",
    "deployment deployments deploy",
    "statefulset statefulsets sts",
    "daemonset daemonsets ds",
    "replicaset replicasets rs",
    "job jobs",
    "cronjob cronjobs cj",
    "service services svc",
    "configmap configmaps cm",
    "secret secrets",
    "ingress ingresses ing",
    "horizontalpodautoscaler horizontalpodautoscalers hpa",
    "poddisruptionbudget poddisruptionbudgets pdb",
    "persistentvolumeclaim persistentvolumeclaims pvc",
    "networkpolicy networkpolicies netpol",
    "resourcequota resourcequotas quota",
    "limitrange limitranges limits",
)
_WORKLOADS = {"deployment", "statefulset", "daemonset"}
_SCALED = {"deployment", "statefulset", "replicaset"}
_PODDED = _WORKLOADS | {"pod", "replicaset", "job", "cronjob"}  # kinds that hold containers
# What may be deleted: nothing that holds data or a credential, nothing of the cluster's.
_DELETED = set(_OWN.values()) - {"persistentvolumeclaim", "secret", "resourcequota", "limitrange"}
_NODES = {"node", "nodes", "no"}
_CREATED = {
    "configmap", "cm", "secret", "job", "serviceaccount", "sa", "poddisruptionbudget", "pdb",
    "quota", "resourcequota",
}  # fmt: skip
_SECRET_TYPES = {"generic", "docker-registry", "tls"}
_SECRETS = {"secret", "secrets"}
_NO_VALUES = {"name", "wide"}  # -o formats that show no field of the object


@dataclass(frozen=True)
class _Verb:
    flags: frozenset[str]  # beyond the common ones; a flag ending in "=" takes a value
    subs: frozenset[str] = frozenset()  # the word after the verb, where there must be one
    kinds: frozenset[str] | None = None  # the kinds it may name; None: any (it only reads)
    nodes: bool = False  # its objects are nodes, by name


def _verb(
    flags: str = "", subs: str = "", kinds: set[str] | None = None, nodes: bool = False
) -> _Verb:
    return _Verb(
        frozenset(flags.split()),
        frozenset(subs.split()),
        None if kinds is None else frozenset(kinds),
        nodes,
    )


_COMMON = frozenset(
    "-n= --namespace= -o= --output= --no-headers --show-labels --show-kind --sort-by= "
    "--timeout= --ignore-not-found -h --help --dry-run= --request-timeout=".split()
)
_ACROSS = "-A --all-namespaces -l= --selector= --field-selector="  # only for verbs that read
_FILE = "-f= --filename= -R --recursive"
_OWN_KINDS = set(_OWN.values())
_GRAMMAR: dict[str, _Verb] = {
    # Reading.
    "get": _verb(f"{_ACROSS} -w --watch --show-managed-fields --chunk-size= --subresource="),
    "describe": _verb(f"{_ACROSS} --show-events"),
    "logs": _verb(
        "-l= --selector= -c= --container= -p --previous --tail= --since= --since-time= "
        "--timestamps --all-containers --prefix -f --follow --limit-bytes= "
        "--max-log-requests= --ignore-errors --pod-running-timeout="
    ),
    "top": _verb(f"{_ACROSS} --containers --sum", subs="pod pods po node nodes no"),
    "events": _verb(f"{_ACROSS} --for= --types="),
    "explain": _verb("--recursive --api-version="),
    "api-resources": _verb("--api-group= --namespaced --verbs="),
    "api-versions": _verb(),
    "version": _verb(),
    "wait": _verb(f"{_ACROSS} --for= --all {_FILE}"),
    "auth": _verb("-A --all-namespaces", subs="can-i whoami"),
    "diff": _verb(f"{_FILE} --server-side"),
    # Changing one object of a namespace's own kinds.
    "rollout": _verb(
        "--to-revision= --revision= -w --watch",
        subs="status history undo restart pause resume",
        kinds=_WORKLOADS,
    ),
    "scale": _verb("--replicas= --current-replicas=", kinds=_SCALED),
    "autoscale": _verb("--min= --max= --cpu-percent= --name=", kinds=_SCALED),
    "set": _verb(
        "-c= --containers= --limits= --requests= --overwrite --list --from= --keys= --prefix=",
        subs="image env resources",
        kinds=_PODDED,
    ),
    "patch": _verb("-p= --patch= --type= --subresource=", kinds=_OWN_KINDS),
    "edit": _verb(kinds=_OWN_KINDS),
    "annotate": _verb("--overwrite", kinds=_OWN_KINDS),
    "label": _verb("--overwrite", kinds=_OWN_KINDS),
    # Nodes, by name.
    "taint": _verb("--overwrite", nodes=True),
    "cordon": _verb(nodes=True),
    "uncordon": _verb(nodes=True),
    "drain": _verb(
        "--ignore-daemonsets --delete-emptydir-data --force --grace-period=",
        nodes=True,
    ),
    # Their own rules, in ``_kubectl``.
    "apply": _verb(f"{_FILE} --server-side --field-manager= --force-conflicts"),
    "delete": _verb(f"{_FILE} -l= --selector= --grace-period= --force --cascade= --wait --now"),
    "create": _verb(
        f"{_FILE} --from-literal= --from= --image= --type= --docker-server= --docker-username= "
        "--docker-password= --docker-email= --hard= --min-available= --max-unavailable= "
        "--selector= --schedule= --cert= --key="
    ),
}
_HELM: dict[str, frozenset[str]] = {
    "status": frozenset({"--revision=", "--show-resources"}),
    "history": frozenset({"--max="}),
    "list": frozenset({"-a", "--all", "-q", "--short", "--failed", "--pending", "--deployed"}),
    "get": frozenset({"--revision="}),
}
_HELM_COMMON = frozenset(
    {"-n=", "--namespace=", "-A", "--all-namespaces", "-o=", "--output=", "--timeout="}
)
_HELM_GET = {"notes", "metadata"}  # values, manifest, hooks and all can print a Secret's data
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


def split(command: str, holes: list[tuple[int, int]] | None = None) -> list[Words | str]:
    """The command as lists of words with the operators ``|`` and ``&&`` between them, exactly
    as a shell would split it once its placeholders are quoted (their places are added to
    ``holes``). Raises for anything a shell would do something more with."""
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
        elif char == "<":
            # A placeholder: the whole word, or the rest of a word after "=".
            found = _PLACEHOLDER.match(command, i)
            before = "".join(word) if word is not None else ""
            ends = found is not None and (found.end() == n or command[found.end()] in " \t")
            if found is None or not ends or (before and not before.endswith("=")):
                raise _Refused
            word = (word or []) + [found.group()]
            if holes is not None:
                holes.append(found.span())
            i = found.end()
        elif char in _BARE:
            if char == "=" and word is None:
                raise _Refused  # zsh: "=name" is the path of the command "name"
            word = (word or []) + [char]
            i += 1
        else:
            raise _Refused
    end_word()
    if not words:
        raise _Refused
    parts.append(words)
    return parts


def _flags(words: Words, allowed: frozenset[str]) -> tuple[Words, dict[str, list[str]]]:
    """The words that are not flags, and the flags with their values. Raises for a flag that is
    not allowed here, or ``--``. In ``allowed`` a flag ending in ``=`` takes a value, as
    ``--flag=value`` or the next word."""
    plain: Words = []
    given: dict[str, list[str]] = {}
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if word in ("--", "-"):
            raise _Refused
        if not word.startswith("-"):
            plain.append(word)
            continue
        name, equals, value = word.partition("=")
        if name in allowed:  # a switch
            if equals and value not in ("true", "false"):
                raise _Refused
            given.setdefault(name, []).append(value or "true")
            continue
        if name + "=" not in allowed:
            raise _Refused
        if not equals:
            if i >= len(words):
                raise _Refused
            value = words[i]
            i += 1
        given.setdefault(name, []).append(value)
    return plain, given


def _has(given: dict[str, list[str]], *names: str) -> list[str]:
    return [value for name in names for value in given.get(name, [])]


def _local_file(value: str) -> None:
    """A manifest beside the reader: a relative path to a YAML or JSON file, or a placeholder."""
    if _PLACEHOLDER.fullmatch(value):
        return
    if not _MANIFEST.match(value) or ".." in value or _HOSTLIKE.match(value):
        raise _Refused


def _kind(word: str) -> str:
    """``deployments.apps`` -> ``deployments``."""
    return word.split(".", 1)[0].lower()


def _objects(plain: Words, own: dict[str, str] = _OWN) -> list[str]:
    """The kinds a command names, each in its first spelling. Two shapes and no other:
    ``KIND[,KIND] NAME...`` and ``KIND/NAME...``. Raises for a kind that is not one of ``own``,
    a name that is not a name, or no name at all."""
    if not plain:
        raise _Refused
    if all("/" in word for word in plain):
        kinds = []
        for word in plain:
            kind, _, name = word.partition("/")
            if _kind(kind) not in own or not _NAME.match(name):
                raise _Refused
            kinds.append(own[_kind(kind)])
        return kinds
    if any("/" in word for word in plain) or len(plain) < 2:
        raise _Refused
    listed = [_kind(k) for k in plain[0].split(",")]
    if any(k not in own for k in listed) or not all(_NAME.match(name) for name in plain[1:]):
        raise _Refused
    return [own[k] for k in listed]


def _known_image(image: str, known_text: str) -> None:
    if not _PLACEHOLDER.fullmatch(image) and (not image or image not in known_text):
        raise _Refused


def _kubectl(words: Words, known_text: str) -> None:
    # "kubectl -n shop get pods": the namespace may come first. Any other flag before the verb
    # is one that chooses the cluster or the user.
    first: Words = []
    while words and words[0].startswith("-"):
        take = 1 if words[0].startswith("--namespace=") else 2
        if take == 2 and words[0] not in ("-n", "--namespace"):
            raise _Refused
        first, words = first + words[:take], words[take:]
    if not words or words[0] not in _GRAMMAR:
        raise _Refused
    verb = words[0]
    rule = _GRAMMAR[verb]
    plain, given = _flags(words[1:] + first, _COMMON | rule.flags)
    for value in _has(given, "-f", "--filename"):
        _local_file(value)
    if not all(_NAME.match(value) for value in _has(given, "-n", "--namespace")):
        raise _Refused
    if not all(_OUTPUT.match(value) for value in _has(given, "-o", "--output")):
        raise _Refused
    if rule.subs:
        if not plain or plain[0] not in rule.subs:
            raise _Refused
        sub, plain = plain[0], plain[1:]
    else:
        sub = ""

    # ``create secret ... --dry-run=client -o yaml`` prints only what the reader typed.
    if verb != "create" and any(_names_secrets(word) for word in plain):
        if verb == "edit" or set(_has(given, "-o", "--output")) - _NO_VALUES:
            raise _Refused
    if verb == "set" and "--list" in given and "--from" in given:
        raise _Refused

    if rule.nodes:
        if verb == "taint":  # taint nodes NAME key=value:Effect
            if len(plain) < 3 or plain[0] not in _NODES or not _NAME.match(plain[1]):
                raise _Refused
            if not all(_TAINT.match(word) for word in plain[2:]):
                raise _Refused
        elif not plain or not all(_NAME.match(name) for name in plain):
            raise _Refused
    elif verb == "set":
        # set image deploy/web app=IMAGE; set env deploy/web KEY=value; set resources deploy/web
        targets = [w for w in plain if "=" not in w and not w.endswith("-")]
        pairs = [w for w in plain if "=" in w or w.endswith("-")]
        if set(_objects(targets)) - (rule.kinds or frozenset()):
            raise _Refused
        if sub == "image":
            if not pairs:
                raise _Refused
            for pair in pairs:
                _known_image(pair.partition("=")[2], known_text)
    elif verb in ("label", "annotate"):
        # One object, "KIND NAME" or "KIND/NAME", then key=value or key- and nothing else.
        cut = 1 if plain and "/" in plain[0] and "=" not in plain[0] else 2
        pairs = plain[cut:]
        if len(_objects(plain[:cut])) != 1 or not pairs:
            raise _Refused
        if not all(_PAIR.match(pair) for pair in pairs):
            raise _Refused
    elif verb == "patch":
        if len(_objects(plain)) != 1:
            raise _Refused
        for patch in _has(given, "-p", "--patch"):
            if "image" not in patch.lower():
                continue
            # A merge patch says image: X; a JSON patch says path .../image, value X.
            for image in _IMAGE_IN_PATCH.findall(patch) + _VALUE_IN_PATCH.findall(patch):
                _known_image(image, known_text)
    elif rule.kinds is not None:  # rollout, scale, autoscale, edit
        if set(_objects(plain)) - rule.kinds:
            raise _Refused
    elif verb == "create":
        _create(plain, given, known_text)
    elif verb == "delete":
        _delete(plain, given)
    elif verb == "apply":
        if plain or not _has(given, "-f", "--filename"):
            raise _Refused
    elif not all(_readable(word) for word in plain):
        raise _Refused


def _names_secrets(word: str) -> bool:
    """``secret``, ``secret/db``, ``pods,secrets``. A pod called "secret" counts too: harmless."""
    return any(_kind(part.partition("/")[0]) in _SECRETS for part in word.split(","))


def _readable(word: str) -> bool:
    """A word a reading verb may be given: a kind, a name, ``kind/name``, a list of kinds."""
    return all(_NAME.match(part) for part in re.split(r"[/,]", word))


def _create(plain: Words, given: dict[str, list[str]], known_text: str) -> None:
    if _has(given, "-f", "--filename"):
        if plain:
            raise _Refused
        return
    if not plain or plain[0] not in _CREATED:
        raise _Refused
    names = plain[1:]
    if plain[0] == "secret":
        if not names or names[0] not in _SECRET_TYPES:
            raise _Refused
        names = names[1:]
    if len(names) != 1 or not _NAME.match(names[0]):
        raise _Refused
    for image in given.get("--image", []):
        _known_image(image, known_text)
    for source in given.get("--from", []):  # create job x --from=cronjob/y
        if _objects([source]) != ["cronjob"]:
            raise _Refused


def _delete(plain: Words, given: dict[str, list[str]]) -> None:
    by_file = bool(_has(given, "-f", "--filename"))
    selectors = _has(given, "-l", "--selector")
    if by_file:
        if plain or selectors:
            raise _Refused
        return
    if selectors:
        # delete pods -l app=web: kinds only, and a selector that cannot mean "everything".
        if len(plain) != 1 or any(_kind(k) not in _OWN for k in plain[0].split(",")):
            raise _Refused
        kinds = [_OWN[_kind(k)] for k in plain[0].split(",")]
        parts = [part for value in selectors for part in value.split(",")]
        if not parts or not all(_SELECTOR.match(part) for part in parts):
            raise _Refused
    else:
        kinds = _objects(plain)
    if set(kinds) - _DELETED:
        raise _Refused


def _helm(words: Words) -> None:
    if not words or words[0] not in _HELM:
        raise _Refused
    plain, given = _flags(words[1:], _HELM_COMMON | _HELM[words[0]])
    # ``status -o yaml`` is the whole release, its values and manifest with it.
    formats = {"table"} if words[0] == "status" else _HELM_OUTPUT
    if set(_has(given, "-o", "--output")) - formats:
        raise _Refused
    if not all(_NAME.match(value) for value in _has(given, "-n", "--namespace")):
        raise _Refused
    if words[0] == "get":
        if not plain or plain[0] not in _HELM_GET:
            raise _Refused
        plain = plain[1:]
    if not all(_NAME.match(name) for name in plain):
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


def keep(command: str, known_text: str) -> str | None:
    """A command written by a model, as it may be shown to a person to copy: itself, with its
    placeholders in single quotes. None when it may not be shown. ``known_text`` is what the
    model was shown: an address or an image is kept only when it came from there."""
    if any(url.rstrip(".,;:!?") not in known_text for url in _URL.findall(command)):
        return None
    holes: list[tuple[int, int]] = []
    try:
        after = "&&"
        for part in split(command, holes):
            if isinstance(part, str):
                after = part
                continue
            if after == "|":
                _filter(part)
            elif part[0] == "kubectl":
                _kubectl(part[1:], known_text)
            elif part[0] == "helm":
                _helm(part[1:])
            else:
                raise _Refused
    except _Refused:
        return None
    for start, end in reversed(holes):
        command = f"{command[:start]}'{command[start:end]}'{command[end:]}"
    return command
