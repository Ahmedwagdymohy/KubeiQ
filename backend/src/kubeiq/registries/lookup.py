"""Ask a public registry which tags a repository has, the way ``docker pull`` would, without
signing in (ADR 0030).

The image name was written by whoever may create a pod, and the registry it names answers with
more addresses: a token service, a next page, a redirect. Each of them goes through
``core/public_https``. No credentials are ever sent: KubeiQ does not read pull Secrets, so a
private repository simply has no answer.
"""

import asyncio
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from email.message import Message
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from loguru import logger

from kubeiq.collectors.models import NearbyTag
from kubeiq.core import public_https
from kubeiq.core.public_https import Answer, FetchError, NotPublicError
from kubeiq.detectors.commands import image_repository
from kubeiq.registries.nearest import TAG, nearest

MAX_IMAGES = 5  # per scan
SCAN_SECONDS = 10.0  # for all of them together
MAX_PAGES = 10
PAGE = 1000
MAX_REDIRECTS = 3
MAX_BYTES = 5 * 1024 * 1024  # per repository, all pages together
MAX_TOKEN_BYTES = 64 * 1024
KEEP = 15 * 60.0  # seconds an answer is used again; Watch asks every few minutes
KEEP_FAILURE = 5 * 60.0
KEEP_LIMITED = 30 * 60.0  # a registry that said "too many requests"
MAX_KEPT = 500

_HUB = "registry-1.docker.io"
_HUB_NAMES = {"docker.io", "index.docker.io", _HUB}
# The registry API's own rule for repository names.
_PATH = re.compile(
    r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)*"
)
_SCOPE = re.compile(rf"repository:{_PATH.pattern}:pull")
_PARAMETER = re.compile(r'([a-z_]{1,20})="([^"\\]{0,1024})"')
_TOKEN = re.compile(r"[A-Za-z0-9._~+/:=-]{1,16384}")
_NEXT = re.compile(r'<([^<>]{1,2048})>\s*;\s*rel="?next"?')


class LookupFailedError(Exception):
    """The registry gave no list. The text completes "docker.io ..."."""

    def __init__(self, message: str, keep: float = KEEP_FAILURE) -> None:
        super().__init__(message)
        self.keep = keep


@dataclass(frozen=True)
class Repository:
    host: str
    path: str

    @property
    def registry(self) -> str:
        return "docker.io" if self.host == _HUB else self.host


def parse(image: str) -> tuple[Repository, str] | None:
    """The repository and tag of an image as a node would read them. None when there is nothing
    to look up: a digest, a name that is not valid, or a registry that cannot be public."""
    if "@" in image:
        return None
    name = image_repository(image)
    tag = image[len(name) + 1 :] or "latest"
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, path = first.removesuffix(":443"), rest
    else:
        host, path = _HUB, name
    if host in _HUB_NAMES:
        host, path = _HUB, path if "/" in path else f"library/{path}"
    if not public_https.is_host(host) or len(path) > 255 or not _PATH.fullmatch(path):
        return None
    return (Repository(host, path), tag) if TAG.fullmatch(tag) else None


@dataclass
class _Client:
    """One repository: everything it may use is counted here."""

    deadline: float
    bytes_left: int = field(default_factory=lambda: MAX_BYTES)
    tags: list[str] = field(default_factory=list)
    complete: bool = False

    def _get(self, url: str, token: str | None) -> Answer:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        answer = public_https.get(url, headers, deadline=self.deadline, max_bytes=self.bytes_left)
        self.bytes_left -= len(answer.body)
        return answer

    def read(self, repository: Repository) -> None:
        """Fill ``tags``. A failure after the first page keeps what was read."""
        url = f"https://{repository.host}/v2/{repository.path}/tags/list?n={PAGE}"
        url, answer, token = self._first(url, repository)
        for _ in range(MAX_PAGES):
            self.tags += _tags(answer)
            following = _next_page(url, answer.headers)
            if following is None:
                self.complete = True
                return
            url = following
            try:
                answer = self._get(url, token)
            except FetchError:
                return
            if answer.status != 200:
                return

    def _first(self, url: str, repository: Repository) -> tuple[str, Answer, str | None]:
        """The first page, after the redirects and the token it may take."""
        token: str | None = None
        for _ in range(MAX_REDIRECTS + 2):
            answer = self._get(url, token)
            if answer.status in (301, 302, 303, 307, 308):
                # Checked like the first address. A token is for the server that asked for it.
                url, token = urljoin(url, answer.headers.get("Location") or ""), None
                continue
            if answer.status == 401 and token is None:
                token = self._token(answer.headers, repository)
                continue
            if answer.status == 200:
                return url, answer, token
            raise _refusal(answer.status)
        raise LookupFailedError("sent KubeiQ in circles")

    def _token(self, headers: Message, repository: Repository) -> str:
        """An anonymous token from the service the registry names, for pulling this repository."""
        kind, _, rest = (headers.get("WWW-Authenticate") or "").partition(" ")
        asked = dict(_PARAMETER.findall(rest))
        realm = asked.get("realm", "")
        if kind.lower() != "bearer" or not realm:
            raise LookupFailedError("asks for a sign-in")
        if "?" in realm or "#" in realm:
            raise LookupFailedError("names a token service KubeiQ does not use")
        scope = asked.get("scope", "")
        if not _SCOPE.fullmatch(scope):
            scope = f"repository:{repository.path}:pull"
        wanted = {"service": asked["service"]} if asked.get("service") else {}
        answer = public_https.get(
            f"{realm}?{urlencode({**wanted, 'scope': scope})}",
            {"Accept": "application/json"},
            deadline=self.deadline,
            max_bytes=MAX_TOKEN_BYTES,
        )
        if answer.status != 200:
            raise _refusal(answer.status)
        body = _json(answer)
        token = body.get("token") or body.get("access_token")
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise LookupFailedError("asks for a sign-in")
        return token


def _refusal(status: int) -> LookupFailedError:
    if status == 429:
        return LookupFailedError("allows no more requests for now", KEEP_LIMITED)
    if status in (401, 403):
        return LookupFailedError("does not show this repository without a sign-in")
    if status == 404:
        return LookupFailedError("does not have this repository")
    return LookupFailedError(f"answered {status}")


def _json(answer: Answer) -> dict[str, object]:
    try:
        body = json.loads(answer.body)
    except (ValueError, RecursionError) as exc:
        raise LookupFailedError("sent an answer KubeiQ cannot read") from exc
    if not isinstance(body, dict):
        raise LookupFailedError("sent an answer KubeiQ cannot read")
    return body


def _tags(answer: Answer) -> list[str]:
    found = _json(answer).get("tags")
    return (
        [t for t in found if isinstance(t, str) and TAG.fullmatch(t)]
        if isinstance(found, list)
        else []
    )


def _next_page(url: str, headers: Message) -> str | None:
    """The next page of the same list on the same server, or None."""
    match = _NEXT.search(headers.get("Link") or "")
    if match is None:
        return None
    here, there = urlsplit(url), urlsplit(urljoin(url, match[1]))
    if (there.scheme, there.netloc, there.path) != (here.scheme, here.netloc, here.path):
        return None
    return there.geturl() if parse_qs(there.query) != parse_qs(here.query) else None


_kept: OrderedDict[tuple[Repository, str], tuple[float, NearbyTag | str]] = OrderedDict()


def _look_up(image: str, repository: Repository, wanted: str, deadline: float) -> NearbyTag | str:
    """What the registry has instead, or why it did not say."""
    key = (repository, wanted)
    now = time.monotonic()
    if key in _kept and _kept[key][0] > now:
        known = _kept[key][1]
        return known if isinstance(known, str) else known.model_copy(update={"image": image})
    result: NearbyTag | str
    keep = KEEP
    client = _Client(deadline)
    try:
        client.read(repository)
        found = nearest(wanted, client.tags)
        result = NearbyTag(
            image=image,
            registry=repository.registry,
            repository=repository.path,
            wanted=wanted,
            read=len(client.tags),
            complete=client.complete,
            exists=wanted in client.tags,
            tag=found.tag if found else None,
            compatible=found.compatible if found else False,
        )
    except LookupFailedError as exc:
        result, keep = str(exc), exc.keep
    except NotPublicError as exc:
        result, keep = f"was not asked: {exc}", KEEP_FAILURE
    except FetchError as exc:
        result, keep = f"did not answer: {exc}", KEEP_FAILURE
        if time.monotonic() >= deadline:
            keep = 0  # the time may have gone to the images before this one
    _kept[key] = (now + keep, result)
    _kept.move_to_end(key)
    while len(_kept) > MAX_KEPT:
        _kept.popitem(last=False)
    return result


@dataclass(frozen=True)
class Found:
    tags: list[NearbyTag]
    failures: list[str]  # "docker.io allows no more requests for now"


def _run(asked: list[tuple[str, Repository, str]]) -> Found:
    deadline = time.monotonic() + SCAN_SECONDS
    found = Found([], [])
    for image, repository, wanted in asked:
        result = _look_up(image, repository, wanted, deadline)
        if isinstance(result, str):
            found.failures.append(f"{repository.registry} {result}")
        else:
            found.tags.append(result)
    return found


async def look_up(images: list[str]) -> Found:
    """The nearest existing tag for each image, for a few of them, in a bounded time. Never
    raises: a diagnosis is complete without this."""
    asked = [(image, *parsed) for image in dict.fromkeys(images) if (parsed := parse(image))]
    if not asked:
        return Found([], [])
    try:
        # Looking up a name has no timeout of its own, so the thread may outlive the wait.
        return await asyncio.wait_for(asyncio.to_thread(_run, asked[:MAX_IMAGES]), SCAN_SECONDS + 2)
    except TimeoutError:
        return Found([], ["The registry did not answer: it took too long"])
    except Exception:
        logger.exception("Registry lookup failed")
        return Found([], ["The registry lookup failed"])
