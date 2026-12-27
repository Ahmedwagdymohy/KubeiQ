"""An API server as a table of paths, for code that reads the cluster with ``get_json``."""

from typing import Any

from kubernetes.client.exceptions import ApiException


class FakeApi:
    """``serve(path, items)`` for a list, or a dict for one object. ``refuse`` answers 403, as a
    role without the permission does. Anything else is 404."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.refused: set[str] = set()
        self.calls: list[str] = []
        self.page = 0  # objects per page; 0: all of them

    def serve(self, path: str, answer: list[dict[str, Any]] | dict[str, Any]) -> None:
        self.answers[path] = answer

    def refuse(self, *paths: str) -> None:
        self.refused.update(paths)

    def groups(self, **resources: list[str]) -> None:
        """``groups(security_istio_io=[...])``: which API groups exist and what they serve."""
        names = {key.replace("_", "."): found for key, found in resources.items()}
        self.answers["/apis"] = {
            "groups": [{"name": n, "preferredVersion": {"version": "v1"}} for n in names]
        }
        for name, found in names.items():
            self.answers[f"/apis/{name}/v1"] = {
                "resources": [
                    {"name": r, "kind": r.capitalize(), "verbs": ["list", "get"]} for r in found
                ]
            }

    def get_json(
        self, _api: Any, path: str, query: list[tuple[str, str]] | None = None, *_: Any
    ) -> dict[str, Any]:
        self.calls.append(path)
        if path in self.refused:
            raise ApiException(status=403, reason="Forbidden")
        if path not in self.answers:
            raise ApiException(status=404, reason="Not Found")
        answer = self.answers[path]
        if isinstance(answer, dict):
            return answer
        start = int(dict(query or []).get("continue") or 0)
        end = start + (self.page or len(answer) or 1)
        more = {"continue": str(end)} if end < len(answer) else {}
        return {"items": answer[start:end], "metadata": more}


def meta(name: str, namespace: str | None = "shop", **more: Any) -> dict[str, Any]:
    return {"name": name, **({"namespace": namespace} if namespace else {}), **more}


def deployment(
    name: str, namespace: str = "shop", labels: dict[str, str] | None = None, **spec: Any
) -> dict[str, Any]:
    labels = labels or {"app": name}
    return {
        "metadata": meta(name, namespace),
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [], **spec}},
        },
    }


def pod(
    name: str,
    namespace: str = "shop",
    labels: dict[str, str] | None = None,
    owned: bool = True,
    containers: tuple[str, ...] = ("app",),
    **spec: Any,
) -> dict[str, Any]:
    owner = [{"kind": "ReplicaSet", "name": "x", "controller": True}] if owned else []
    return {
        "metadata": meta(name, namespace, labels=labels or {}, ownerReferences=owner),
        "spec": {"containers": [{"name": c} for c in containers], **spec},
        "status": {"phase": "Running"},
    }


def policy(name: str, namespace: str = "shop", **spec: Any) -> dict[str, Any]:
    return {"metadata": meta(name, namespace), "spec": spec}
