"""A small LDAP server on this machine, speaking the real protocol over real TLS.

It is as literal as a directory: names match without regard to case, a filter means what it says,
and a sign-in without a password "succeeds", which is the trap RFC 4513 warns about.
"""

import socket
import ssl
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Any

from ldap3.protocol.rfc4511 import (
    BindResponse,
    ExtendedResponse,
    LDAPMessage,
    MessageID,
    PartialAttribute,
    PartialAttributeList,
    ProtocolOp,
    SearchResultDone,
    SearchResultEntry,
)
from pyasn1.codec.ber import encoder

from fake_certs import Certificate

START_TLS = "1.3.6.1.4.1.1466.20037"
IN_CHAIN = "1.2.840.113556.1.4.1941"
BIND, UNBIND, SEARCH, EXTENDED = 0x60, 0x42, 0x63, 0x77  # the requests' tags
SERVICE_DN = "cn=kubeiq,dc=acme,dc=io"
SERVICE_PASSWORD = "service-secret"  # noqa: S105 - of the fake
BASE = "dc=acme,dc=io"


@dataclass
class Entry:
    dn: str
    attributes: dict[str, list[bytes]]
    password: str = ""


@dataclass
class FakeLdap:
    certificate: Certificate = field(default_factory=Certificate)
    starttls: bool = False
    offers_starttls: bool = True
    entries: list[Entry] = field(default_factory=list)
    fail_searches: int = 0  # an LDAP result code to answer every search with
    binds: list[tuple[str, str, bool]] = field(default_factory=list)  # name, password, encrypted

    def __post_init__(self) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.NamedTemporaryFile(suffix=".pem") as file:
            file.write(self.certificate.key_pem + self.certificate.pem.encode())
            file.flush()
            self.context.load_cert_chain(file.name)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self.listener.close()

    # What is in the directory

    def person(self, uid: str, password: str, id: bytes, **more: Any) -> Entry:
        entry = Entry(
            more.pop("dn", f"uid={uid},ou=people,{BASE}"),
            {
                "objectClass": [b"person"],
                "uid": [uid.encode()],
                "sAMAccountName": [uid.encode()],
                "mail": [f"{uid}@acme.io".encode()],
                "objectGUID": [id],
                "entryUUID": [b"uuid-" + id.hex().encode()],
            },
            password,
        )
        self.entries.append(entry)
        return entry

    def group(self, cn: str, *members: str) -> str:
        dn = f"cn={cn},ou=groups,{BASE}"
        members_ = [m.encode() for m in members]
        self.entries.append(Entry(dn, {"objectClass": [b"group"], "member": members_}))
        return dn

    # The protocol

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        encrypted = False
        try:
            if not self.starttls:
                connection = self.context.wrap_socket(connection, server_side=True)
                encrypted = True
            data = b""
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    return
                data += chunk
                while data and (size := _size(data)) and len(data) >= size:
                    (_, (number, (kind, request), *_)), data = _read(data)
                    if kind == UNBIND:
                        return
                    for name, answer in self._answer(kind, request, encrypted):
                        connection.sendall(_message(number[1][-1], name, answer))
                    if kind == EXTENDED and self.offers_starttls:
                        connection = self.context.wrap_socket(connection, server_side=True)
                        encrypted = True
        except (OSError, ssl.SSLError):
            pass
        finally:
            connection.close()

    def _answer(self, kind: int, request: Any, encrypted: bool) -> list[tuple[str, Any]]:
        parts = [value for _, value in request]
        if kind == EXTENDED:
            code = 0 if parts[0].decode() == START_TLS and self.offers_starttls else 2
            return [("extendedResp", _result(ExtendedResponse(), code))]
        if kind == BIND:
            name, password = parts[1].decode(), parts[2].decode()
            self.binds.append((name, password, encrypted))
            return [("bindResponse", _result(BindResponse(), self._bind(name, password)))]
        assert kind == SEARCH, kind
        if self.fail_searches:
            return [("searchResDone", _result(SearchResultDone(), self.fail_searches))]
        base, scope, where = parts[0].decode().lower(), parts[1][0], request[6]
        if base != BASE and not any(e.dn.lower() == base for e in self.entries):
            return [("searchResDone", _result(SearchResultDone(), 32))]
        found = [
            e
            for e in self.entries
            if (e.dn.lower() == base if scope == 0 else e.dn.lower().endswith(base))
            and self._matches(e, *where)
        ]
        if scope == 0 and base == BASE:
            return [("searchResDone", _result(SearchResultDone(), 0))]
        wanted = {value.decode().lower() for _, value in parts[7]}
        answers = [("searchResEntry", _entry(e, wanted)) for e in found]
        return [*answers, ("searchResDone", _result(SearchResultDone(), 0))]

    def _bind(self, name: str, password: str) -> int:
        if not password.split("\0")[0]:  # "unauthenticated bind": success, and nobody
            return 0
        if (name.lower(), password) == (SERVICE_DN, SERVICE_PASSWORD):
            return 0
        known = [e for e in self.entries if e.dn.lower() == name.lower() and e.password]
        return 0 if known and known[0].password == password else 49

    def _matches(self, entry: Entry, kind: int, part: Any) -> bool:
        if kind == 0xA0:  # and
            return all(self._matches(entry, *p) for p in part)
        if kind == 0xA1:  # or
            return any(self._matches(entry, *p) for p in part)
        if kind == 0x87:  # present
            return bool(_values(entry, part.decode()))
        if kind == 0xA3:  # equality
            name, wanted = part[0][1].decode(), part[1][1].lower()
            return wanted in [v.lower() for v in _values(entry, name)]
        if kind == 0xA9:  # a matching rule
            given = dict(part)
            if given[0x81].decode() == IN_CHAIN and given[0x82] == b"member":
                return self._in_chain(entry, given[0x83].decode().lower(), set())
        return False

    def _in_chain(self, group: Entry, dn: str, seen: set[str]) -> bool:
        if group.dn in seen:
            return False
        seen.add(group.dn)
        members = {m.decode().lower() for m in _values(group, "member")}
        return dn in members or any(
            self._in_chain(e, dn, seen) for e in self.entries if e.dn.lower() in members
        )


def _values(entry: Entry, name: str) -> list[bytes]:
    return next((v for k, v in entry.attributes.items() if k.lower() == name.lower()), [])


def _read(data: bytes) -> tuple[tuple[int, Any], bytes]:
    """One BER element as (tag, value) and what follows it. A constructed one's value is a list."""
    size = _size(data)
    long = data[1] & 0x7F if data[1] >= 0x80 else 0
    tag, body, rest = data[0], data[2 + long : size], data[size:]
    if not tag & 0x20:
        return (tag, body), rest
    parts = []
    while body:
        part, body = _read(body)
        parts.append(part)
    return (tag, parts), rest


def _size(data: bytes) -> int:
    """The length of the first message, 0 when it cannot be told yet."""
    if len(data) < 2:
        return 0
    if data[1] < 0x80:
        return 2 + data[1]
    extra = data[1] & 0x7F
    return 2 + extra + int.from_bytes(data[2 : 2 + extra], "big") if len(data) > 1 + extra else 0


def _result(answer: Any, code: int) -> Any:
    answer["resultCode"], answer["matchedDN"], answer["diagnosticMessage"] = code, "", ""
    return answer


def _entry(entry: Entry, wanted: set[str]) -> Any:
    attributes = PartialAttributeList()
    for name, values in entry.attributes.items():
        if name.lower() in wanted:
            attribute = PartialAttribute()
            attribute["type"] = name
            for i, value in enumerate(values):
                attribute["vals"][i] = value
            attributes[len(attributes)] = attribute
    answer = SearchResultEntry()
    answer["object"], answer["attributes"] = entry.dn, attributes
    return answer


def _message(number: int, name: str, answer: Any) -> bytes:
    message = LDAPMessage()
    message["messageID"] = MessageID(number)
    message["protocolOp"] = ProtocolOp().setComponentByName(name, answer)
    return bytes(encoder.encode(message))
