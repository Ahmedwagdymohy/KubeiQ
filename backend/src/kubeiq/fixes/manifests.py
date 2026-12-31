"""Finds a workload's manifest in the files of a repository and writes a typed fix into it
(ADR 0051).

The same typed change Apply Fix makes on the live object (``detectors/changes.py``,
``fixes/plan.py``) is made on the YAML that Git holds, with its comments, order and quoting kept.
Nothing here talks to a Git host or a cluster: it takes file texts and returns one new file text.

A changed value is written over the old one in the file's own text, so the pull request shows
that line and no other. Only a field that has to be added is written by re-emitting the file,
and then the review says how many other lines moved.

A file comes from a repository other people write to, so it is measured before it is trusted: a
size limit, a limit on what its aliases expand to, and a time limit for the whole edit
(``MAX_SECONDS``) that the work checks itself, because a thread cannot be stopped from outside.

What is understood: plain manifests, Kustomize folders (name prefix and suffix, the ``images``
list) and the common shape of a Helm chart's values (``image.tag``, ``resources``). Anything else
is refused with the reason, because a wrong edit in someone's repository is worse than none.
"""

import difflib
import io
import json
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import yaml as pyyaml
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from kubeiq.detectors.changes import Change, SetImage, SetResource, Target
from kubeiq.detectors.commands import image_repository
from kubeiq.fixes import plan
from kubeiq.fixes.plan import PlanError

MAX_DOCS = 200  # per file
MAX_FILE = 512 * 1024
# What a file may hold once every alias is written out. A file of MAX_FILE without aliases stays
# under it; a few lines of nested aliases ("a: &a [x, x]", "b: &b [*a, *a]", ...) do not.
MAX_NODES = 200_000
MAX_SECONDS = 10.0  # for one edit, all files together
KUSTOMIZATIONS = ("kustomization.yaml", "kustomization.yml", "Kustomization")
# How lists are indented under their key: the two styles people and tools write.
_STYLES = ((2, 2, 0), (2, 4, 2), (4, 4, 0), (4, 6, 2))


class ManifestError(Exception):
    """The fix cannot be written into this repository. The text is for the person asking."""


def _is_yaml(path: str) -> bool:
    lower = path.lower()
    return "\n" not in path and any(
        lower.endswith(end) and len(lower) > len(end) for end in (".yaml", ".yml")
    )


def _is_template(text: str) -> bool:
    """Whether a line holds ``{{ ... }}``. Two finds per line: a pattern (``{{.*?}}``) takes
    minutes on one long line of ``{{``, and nothing can stop a pattern that is running."""
    for line in text.split("\n"):
        start = line.find("{{")
        if start >= 0 and line.find("}}", start + 2) >= 0:
            return True
    return False


# When the edit that is running has to be done (``time.monotonic``). Set by ``edit``.
_until: ContextVar[float | None] = ContextVar("manifest_edit_until", default=None)


def _in_time() -> None:
    """Called between the steps of an edit: stops it when it has taken too long."""
    until = _until.get()
    if until is not None and time.monotonic() > until:
        raise ManifestError(
            "The files of this folder took too long to read. Make the change by hand"
        )


@dataclass
class Edited:
    path: str
    before: str
    after: str
    what: str  # "image of web in apps/shop/web.yaml"
    warnings: list[str] = field(default_factory=list)

    @property
    def diff(self) -> str:
        lines = difflib.unified_diff(
            self.before.splitlines(),
            self.after.splitlines(),
            f"a/{self.path}",
            f"b/{self.path}",
            lineterm="",
            n=3,
        )
        return "\n".join(lines)


def _yaml(style: tuple[int, int, int], start: bool) -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 1_000_000  # never wrap a long line
    yaml.indent(mapping=style[0], sequence=style[1], offset=style[2])
    yaml.explicit_start = start
    return yaml


def _dump(yaml: YAML, docs: list[Any]) -> str:
    out = io.StringIO()
    yaml.dump_all(docs, out)
    return out.getvalue()


def _round_trip(yaml: YAML, text: str, path: str) -> list[Any]:
    """The documents as ruamel reads them: with where each value is written. Only for a text
    that ``_parsed`` accepted."""
    _in_time()
    try:
        return list(yaml.load_all(text))
    except (YAMLError, RecursionError, ValueError) as exc:
        raise ManifestError(f"{path} is not valid YAML") from exc


def _load(text: str, path: str) -> tuple[YAML, list[Any], int]:
    """The documents of a file, with the writer that changes the fewest lines when nothing is
    edited, and how many lines that is."""
    best: tuple[int, YAML, list[Any]] | None = None
    for style in _STYLES:
        for start in (text.lstrip().startswith("---"), not text.lstrip().startswith("---")):
            yaml = _yaml(style, start)
            docs = _round_trip(yaml, text, path)
            _in_time()
            noise = _changed_lines(text, _dump(yaml, docs))
            if best is None or noise < best[0]:
                best = (noise, yaml, docs)
            if noise == 0:
                return yaml, docs, 0
    assert best is not None  # noqa: S101 - the loops above always run
    return best[1], best[2], best[0]


def _changed_lines(before: str, after: str) -> int:
    if before == after:
        return 0
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    return sum(
        max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"
    )


def _plain(node: Any) -> Any:
    """The same data as plain dicts and lists, which ``fixes.plan`` reads."""
    if isinstance(node, dict):
        return {str(k): _plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    return node


def _is(doc: Any, target: Target, names: set[str]) -> bool:
    if not isinstance(doc, dict) or doc.get("kind") != target.kind:
        return False
    meta = doc.get("metadata")
    if not isinstance(meta, dict) or meta.get("name") not in names:
        return False
    namespace = meta.get("namespace")
    return namespace is None or namespace == target.namespace


def _kustomization(files: dict[str, str], folder: str) -> tuple[str, Any] | None:
    for name in KUSTOMIZATIONS:
        path = f"{folder}/{name}" if folder else name
        if path in files:
            docs = _parsed(files[path], path)
            return (path, docs[0]) if docs else None
    return None


def _names(target: Target, files: dict[str, str], folder: str) -> set[str]:
    """What the object may be called in the files: Kustomize adds a prefix and a suffix."""
    names = {target.name}
    found = _kustomization(files, folder)
    data = found[1] if found else None
    if isinstance(data, dict):
        prefix, suffix = str(data.get("namePrefix") or ""), str(data.get("nameSuffix") or "")
        name = target.name
        if prefix and name.startswith(prefix):
            name = name[len(prefix) :]
        if suffix and name.endswith(suffix):
            name = name[: -len(suffix)]
        names.add(name)
    return names


def order(paths: list[str], target: Target) -> list[str]:
    """Which files to read first: the ones named after the workload or its kind."""
    name, kind = target.name.lower(), target.kind.lower()

    def rank(path: str) -> tuple[int, int, str]:
        base = path.rsplit("/", 1)[-1].lower()
        first = 0 if name in base else 1 if kind in base else 2
        return first, path.count("/"), path

    return sorted((p for p in paths if _is_yaml(p)), key=rank)


def _token(value: Any, quote: str) -> str:
    """``value`` as YAML that reads back as the same value, in the quotes the file used."""
    if not isinstance(value, str):
        return json.dumps(value)
    if quote == "'":
        return "'" + value.replace("'", "''") + "'"
    if quote == '"':
        return json.dumps(value, ensure_ascii=False)
    try:
        plain = pyyaml.safe_load(value) == value and re.fullmatch(r"[A-Za-z0-9._/@:+-]+", value)
    except pyyaml.YAMLError:
        plain = None
    # A tag like 1.27 would be read as a number without quotes.
    return value if plain and not value.endswith(":") else json.dumps(value, ensure_ascii=False)


def _place(doc: Any, at: list[str]) -> tuple[int, int] | None:
    """Line and column of the value at ``at`` in the file, both from 0."""
    node: Any = doc
    for i, step in enumerate(at):
        key = plan.find(node, step)
        if key is None:
            return None
        if i == len(at) - 1:
            try:
                lc: Any = node.lc  # ruamel keeps where each value was read
                where = lc.item(key) if isinstance(node, list) else lc.value(key)
            except (AttributeError, KeyError, IndexError, TypeError):
                return None
            return int(where[0]), int(where[1])
        node = node[key]
    return None


def _in_place(text: str, doc: Any, edits: list[plan.Edit]) -> str | None:
    """Write each edit over its old value in the text. None when one cannot be found exactly."""
    lines = text.split("\n")
    spots = []
    for step in edits:
        where = _place(doc, step.at)
        if where is None or step.before is None or step.after is None:
            return None
        spots.append((where, step))
    for (row, col), step in sorted(spots, key=lambda spot: spot[0], reverse=True):
        if row >= len(lines) or col >= len(lines[row]):
            return None
        line = lines[row]
        quote = line[col] if line[col] in "'\"" else ""
        old = _token(step.before, quote) if quote else str(step.before)
        if isinstance(step.before, bool) or not line.startswith(old, col):
            return None
        rest = line[col + len(old) :]
        if rest[:1] not in ("", " ", ",", "}", "]", "\r"):
            return None  # the old value is only the start of what is written there
        lines[row] = line[:col] + _token(step.after, quote) + rest
    return "\n".join(lines)


def _nodes(text: str, path: str) -> list[pyyaml.Node] | None:
    """The documents of a file as the nodes YAML is made of, where an alias is the very node its
    anchor names. None when it is not valid YAML. Refused (``ManifestError``) before anything
    is built from it: a file that is too large, or one whose aliases expand to more than
    ``MAX_NODES``. Such a file is small to read and takes minutes to compare."""
    _in_time()
    if len(text.encode()) > MAX_FILE:
        raise ManifestError(f"{path} is too large to change here")
    loader = pyyaml.SafeLoader(text)
    nodes: list[pyyaml.Node] = []
    try:
        while loader.check_node():
            nodes.append(loader.get_node())
            if len(nodes) > MAX_DOCS:
                raise ManifestError(f"{path} holds too many documents")
        sizes: dict[int, int] = {}
        if sum(_size(node, sizes) for node in nodes) > MAX_NODES:
            raise ManifestError(
                f"{path} repeats its content through YAML aliases more than KubeiQ reads. "
                "Make the change by hand"
            )
    except (pyyaml.YAMLError, RecursionError):
        return None
    finally:
        loader.dispose()
    return nodes


def _size(node: pyyaml.Node, sizes: dict[int, int]) -> int:
    """How many nodes ``node`` is with every alias written out, up to just over ``MAX_NODES``.
    ``sizes`` keeps the size of a node that was measured, so a shared one is measured once and
    counted every time it is used."""
    key = id(node)
    known = sizes.get(key)
    if known is not None:
        return known
    sizes[key] = MAX_NODES + 1  # while it is measured: an anchor that holds itself has no end
    total = 1
    if isinstance(node, pyyaml.MappingNode):
        for name, value in node.value:
            total += _size(name, sizes) + _size(value, sizes)
    elif isinstance(node, pyyaml.SequenceNode):
        for value in node.value:
            total += _size(value, sizes)
    sizes[key] = total = min(total, MAX_NODES + 1)
    return total


def _parsed(text: str, path: str) -> list[Any] | None:
    """The documents of a file as plain data; None when it is not valid YAML. Raises
    ``ManifestError`` for a file ``_nodes`` refuses."""
    nodes = _nodes(text, path)
    if nodes is None:
        return None
    loader = pyyaml.SafeLoader("")
    try:
        return [loader.construct_document(node) for node in nodes]
    except (pyyaml.YAMLError, RecursionError, ValueError):  # ValueError: a date that is none
        return None
    finally:
        loader.dispose()


def _unshared(node: Any) -> Any:
    """The same data where no two places hold the same dict or list. YAML aliases are read as
    one shared object, so writing into a plain copy changes every place that uses the anchor."""
    if isinstance(node, dict):
        return {key: _unshared(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_unshared(value) for value in node]
    return node


_MERGE = "tag:yaml.org,2002:merge"


def _key(node: pyyaml.MappingNode, name: str) -> tuple[pyyaml.Node | None, bool]:
    """The value of key ``name``, and whether it is only there through a merge (``<<``)."""
    merged: list[pyyaml.Node] = []
    for key, value in node.value:
        if isinstance(key, pyyaml.ScalarNode) and key.tag == _MERGE:
            merged += value.value if isinstance(value, pyyaml.SequenceNode) else [value]
        elif isinstance(key, pyyaml.ScalarNode) and key.value == name:
            return value, False
    for other in merged:
        found = _key(other, name)[0] if isinstance(other, pyyaml.MappingNode) else None
        if found is not None:
            return found, True
    return None, False


def _step(node: pyyaml.Node, step: str) -> tuple[pyyaml.Node | None, bool]:
    """``plan.find`` on YAML nodes: the node ``step`` leads to, and whether through a merge."""
    if isinstance(node, pyyaml.MappingNode):
        return _key(node, step)
    if not isinstance(node, pyyaml.SequenceNode):
        return None, False
    if step.startswith("name="):
        for item in node.value:
            name = _key(item, "name")[0] if isinstance(item, pyyaml.MappingNode) else None
            if isinstance(name, pyyaml.ScalarNode) and name.value == step.removeprefix("name="):
                return item, False
        return None, False
    if step.isdigit() and int(step) < len(node.value):
        return node.value[int(step)], False
    return None, False


def _shared_at(nodes: list[pyyaml.Node], index: int, at: list[str]) -> int | None:
    """The line (from 1) of the anchored value that an edit at ``at`` would write into, when
    other places of the file use it through an alias or a merge. None when the value is the
    edit's alone."""
    uses: dict[int, int] = {}
    stack = list(nodes)
    while stack:
        node = stack.pop()
        uses[id(node)] = uses.get(id(node), 0) + 1
        if uses[id(node)] > 1:
            continue
        if isinstance(node, pyyaml.MappingNode):
            stack += [part for pair in node.value for part in pair]
        elif isinstance(node, pyyaml.SequenceNode):
            stack += node.value
    node = nodes[index]
    for step in at:
        found, merged = _step(node, step)
        if found is None:
            return None  # the field is added here, in a place of its own
        node = found
        if merged or uses.get(id(node), 0) > 1:
            return int(node.start_mark.line) + 1
    return None


def _rewrite(path: str, text: str, index: int, edits: list[plan.Edit]) -> tuple[str, list[str]]:
    """``text`` with ``edits`` made in its document ``index``, and what to say about it. The
    result is read back and has to hold exactly the edits and nothing else."""
    if _is_template(text):
        raise ManifestError(f"{path} is a template, not plain YAML")
    before = _parsed(text, path)
    nodes = _nodes(text, path)
    if before is None or nodes is None or index >= len(before):
        raise ManifestError(f"{path} is not valid YAML")
    for step in edits:
        line = _shared_at(nodes, index, step.at)
        if line is not None:
            raise ManifestError(
                f"{path} sets this value through a YAML anchor (line {line}) that other places "
                "of the file use too, so the change would reach them as well. "
                "Make the change by hand"
            )
    # Built without the sharing that aliases give: the result has to equal this, so an edit
    # that reaches a second place is never proposed.
    wanted = _unshared(before)
    try:
        for step in edits:
            plan.write(wanted[index], step)
    except PlanError as exc:
        raise ManifestError(str(exc)) from exc
    if wanted == before:
        raise ManifestError(f"{path} already holds this change. The cluster may not be synced yet")
    # One read is enough to write over a value where it stands. The writer that keeps the
    # file's layout is only looked for when a field has to be added.
    after = _in_place(text, _round_trip(_yaml(_STYLES[0], False), text, path)[index], edits)
    if after is not None and _parsed(after, path) == wanted:
        return after, []
    yaml, docs, noise = _load(text, path)
    for step in edits:
        plan.write(docs[index], step)
    _in_time()
    after = _dump(yaml, docs)
    if _parsed(after, path) != wanted:
        raise ManifestError(f"{path} is written in a way KubeiQ cannot change safely")
    if not noise:
        return after, []
    return after, [
        f"Writing {path} also changes the layout of about {noise} other line(s): "
        "its formatting is unusual"
    ]


def _folder(folder: str) -> str:
    folder = folder.strip("/").removeprefix("./").strip("/")
    return "" if folder == "." else folder


def edit(
    files: dict[str, str],
    folder: str,
    change: Change,
    value: str | None,
    until: float | None = None,
) -> Edited:
    """Write ``change`` into the one file that defines its target. ``files``: path to text, the
    YAML files under ``folder`` that were read. Raises ``ManifestError`` when there is not
    exactly one place to write it, and when it takes longer than ``MAX_SECONDS`` or past
    ``until`` (``time.monotonic``), whichever is first. Run it in a thread."""
    limit = time.monotonic() + MAX_SECONDS
    token = _until.set(limit if until is None else min(limit, until))
    try:
        return _edit(files, folder, change, value)
    finally:
        _until.reset(token)


def _edit(files: dict[str, str], folder: str, change: Change, value: str | None) -> Edited:
    target = change.target
    folder = _folder(folder)
    if isinstance(change, SetImage) and (found := _kustomize_image(files, folder, change, value)):
        return found
    names = _names(target, files, folder)
    matches: list[tuple[str, int, Any]] = []
    unreadable: list[str] = []
    for path, text in files.items():
        if path.rsplit("/", 1)[-1] in KUSTOMIZATIONS or f"kind: {target.kind}" not in text:
            continue
        docs = None if len(text.encode()) > MAX_FILE or _is_template(text) else _parsed(text, path)
        if docs is None or len(docs) > MAX_DOCS:
            unreadable.append(path)
            continue
        matches += [(path, i, doc) for i, doc in enumerate(docs) if _is(doc, target, names)]
    if not matches:
        if chart := _values_edit(files, folder, change, value):
            return chart
        why = (
            f" {len(unreadable)} file(s) there are templates or could not be read."
            if unreadable
            else ""
        )
        raise ManifestError(
            f"No file under {folder or 'the repository root'} defines "
            f"{target.kind} {target.name}.{why} Make the change by hand"
        )
    if len(matches) > 1:
        where = ", ".join(sorted({m[0] for m in matches})[:4])
        raise ManifestError(
            f"{target.kind} {target.name} is defined more than once ({where}). "
            "KubeiQ cannot tell which one this cluster uses"
        )
    path, index, doc = matches[0]
    try:
        planned = plan.plan(change, doc, value)
    except PlanError as exc:
        if exc.stale:
            raise ManifestError(
                f"{path} does not hold what the cluster runs, so the fix does not fit it. "
                "The cluster may differ from Git, or an overlay sets this field elsewhere"
            ) from exc
        raise ManifestError(str(exc)) from exc
    after, warnings = _rewrite(path, files[path], index, planned.edits)
    return Edited(path, files[path], after, f"{planned.summary} in {path}", warnings)


def _new_tag(change: SetImage, value: str | None) -> tuple[str, str] | None:
    """The repository and the tag the fix asks for; None when it is not a change of tag."""
    repository = image_repository(change.was)
    try:
        wanted = str(plan.plan(change, _image_stub(change), value).edits[0].after)
    except PlanError as exc:
        raise ManifestError(str(exc)) from exc
    new_repository, _, tag = wanted.rpartition(":")
    if new_repository != repository or not tag or "@" in wanted or "/" in tag:
        return None
    return repository, tag


def _kustomize_image(
    files: dict[str, str], folder: str, change: SetImage, value: str | None
) -> Edited | None:
    """Kustomize sets tags in its ``images`` list. When the image is listed there, that is where
    the tag is, whatever the Deployment's file says."""
    found = _kustomization(files, folder)
    if not found or not isinstance(found[1], dict):
        return None
    path, entries = found[0], found[1].get("images")
    wanted = _new_tag(change, value)
    if not isinstance(entries, list) or wanted is None:
        return None
    repository, tag = wanted
    hits = [
        i
        for i, e in enumerate(entries)
        if isinstance(e, dict) and repository in (e.get("name"), e.get("newName")) and "newTag" in e
    ]
    if len(hits) != 1:
        return None
    was = entries[hits[0]]["newTag"]
    step = plan.Edit(at=["images", str(hits[0]), "newTag"], before=was, after=tag)
    after, warnings = _rewrite(path, files[path], 0, [step])
    note = f"{path} sets this tag for every workload of the folder that uses {repository}"
    return Edited(
        path,
        files[path],
        after,
        f"Set the tag of {repository} to {tag} in {path}",
        [note, *warnings],
    )


def _image_stub(change: SetImage) -> dict[str, Any]:
    """The least of a workload that ``plan`` needs to check a new image."""
    key = "initContainers" if change.init else "containers"
    container = {"name": change.container, "image": change.was}
    return {"spec": {"template": {"spec": {key: [container]}}}}


def _values_edit(
    files: dict[str, str], folder: str, change: Change, value: str | None
) -> Edited | None:
    """A Helm chart in Git: the fix goes into its values, when they have the usual shape
    (``image.repository`` with ``image.tag``, a top-level ``resources``). None when the folder
    is not a chart or its values are shaped differently."""
    prefix = f"{folder}/" if folder else ""
    path = f"{prefix}values.yaml"
    if f"{prefix}Chart.yaml" not in files or path not in files:
        return None
    docs = _parsed(files[path], path)
    values = docs[0] if docs else None
    if not isinstance(values, dict):
        return None
    step: plan.Edit | None = None
    what = ""
    if isinstance(change, SetImage):
        image, wanted = values.get("image"), _new_tag(change, value)
        if (
            wanted
            and isinstance(image, dict)
            and image.get("repository") == wanted[0]
            and image.get("tag") is not None
        ):
            step = plan.Edit(at=["image", "tag"], before=image["tag"], after=wanted[1])
            what = f"Set image.tag to {wanted[1]} in {path}"
    elif isinstance(change, SetResource) and value is None and change.value is not None:
        resources = values.get("resources")
        section = resources.get(change.section) if isinstance(resources, dict) else None
        now = section.get(change.resource) if isinstance(section, dict) else None
        if now is not None and plan.same(now, change.was, quantity=True):
            at = ["resources", change.section, change.resource]
            step = plan.Edit(at=at, before=now, after=change.value)
            what = f"Set resources.{change.section}.{change.resource} to {change.value} in {path}"
    if step is None:
        return None
    after, warnings = _rewrite(path, files[path], 0, [step])
    note = f"{path} is a Helm chart's values. Check that no other values file overrides this one"
    return Edited(path, files[path], after, what, [note, *warnings])
