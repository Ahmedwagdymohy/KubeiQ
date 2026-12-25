"""A tiny API server for one object at a time: GET, and JSON patches with dry run, versions and
conflicts. Enough to test Apply Fix without a cluster."""

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from kubernetes.client.exceptions import ApiException

Hook = Callable[[bool], None]


def refused(status: int, message: str) -> ApiException:
    exc = ApiException(status=status, reason="Refused")
    exc.body = json.dumps({"kind": "Status", "message": message, "code": status})
    return exc


def _apply(obj: dict[str, Any], ops: list[dict[str, Any]]) -> None:
    for op in ops:
        steps = [s.replace("~1", "/").replace("~0", "~") for s in op["path"].split("/")[1:]]
        node: Any = obj
        for step in steps[:-1]:
            node = node[int(step)] if isinstance(node, list) else node[step]
        last = steps[-1]
        if isinstance(node, list):
            if op["op"] == "add" and last == "-":
                node.append(deepcopy(op["value"]))
            elif op["op"] == "remove":
                del node[int(last)]
            else:
                node[int(last)] = deepcopy(op["value"])
        elif op["op"] == "remove":
            del node[last]
        else:
            assert op["op"] == "add" or last in node, op
            node[last] = deepcopy(op["value"])


class FakeCluster:
    def __init__(self, *objects: tuple[str, dict[str, Any]]) -> None:
        self.objects = dict(objects)
        self.version = 100
        for obj in self.objects.values():
            obj["metadata"].setdefault("resourceVersion", str(self.version))
        self.calls: list[tuple[str, str, bool]] = []  # method, path, dry run
        self.before: Hook | None = None  # may raise: the request never arrives
        self.after: Hook | None = None  # may raise: the answer never arrives
        self.mutate: Callable[[dict[str, Any]], None] | None = None  # an admission webhook

    def touch(self, path: str) -> None:
        """Anything else in the cluster writes the object."""
        self.version += 1
        self.objects[path]["metadata"]["resourceVersion"] = str(self.version)

    @property
    def writes(self) -> int:
        return sum(1 for method, _, dry in self.calls if method != "GET" and not dry)

    def request(
        self,
        _api: Any,
        method: str,
        path: str,
        *,
        query: list[tuple[str, Any]] | None = None,
        body: Any = None,
        **_: Any,
    ) -> dict[str, Any]:
        dry = ("dryRun", "All") in (query or [])
        self.calls.append((method, path, dry))
        if method != "GET" and self.before:
            self.before(dry)
        if path not in self.objects:
            raise refused(404, f"{path} not found")
        live = self.objects[path]
        if method == "GET":
            return deepcopy(live)
        assert method == "PATCH"
        new = deepcopy(live)
        _apply(new, body)
        if new["metadata"]["uid"] != live["metadata"]["uid"]:
            raise refused(409, "Precondition failed: UID in precondition")
        if new["metadata"]["resourceVersion"] != live["metadata"]["resourceVersion"]:
            raise refused(409, "the object has been modified; please apply your changes to it")
        if self.mutate:
            self.mutate(new)
        if not dry:
            self.objects[path] = new
            new["metadata"]["generation"] = new["metadata"].get("generation", 1) + 1
            self.touch(path)
        if self.after:
            self.after(dry)
        return deepcopy(new)
