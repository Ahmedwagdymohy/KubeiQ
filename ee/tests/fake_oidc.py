"""An OpenID provider on this machine. It checks what KubeiQ sends, like a real one does."""

import base64
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID = "kubeiq-client"
CLIENT_SECRET = "s3cret:with/odd chars"  # noqa: S105 - of the fake


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class FakeOidc:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.claims: dict[str, Any] = {}  # added to, or put over, the usual claims
        self.without: set[str] = set()  # claims to leave out
        self.sign: Callable[[dict[str, Any]], str] = self.signed
        self.discovery: dict[str, Any] = {}  # put over the discovery document
        self.redirect_token = False
        self.codes: dict[str, dict[str, str]] = {}
        self.requests: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: Any, **headers: str) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                fake.requests.append(self.path)
                if self.path.endswith("/.well-known/openid-configuration"):
                    self._send(200, fake.document())
                elif self.path == "/jwks":
                    self._send(200, {"keys": [fake.jwk()]})
                else:
                    self._send(404, {})

            def do_POST(self) -> None:
                fake.requests.append(self.path)
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
                form = {k: v[0] for k, v in parse_qs(raw).items()}
                if fake.redirect_token:
                    self._send(307, {}, Location=f"{fake.issuer}/elsewhere")
                    return
                self._send(*fake.exchange(form, self.headers.get("Authorization", "")))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def document(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
        } | self.discovery

    def jwk(self) -> dict[str, Any]:
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**public, "kid": "one", "use": "sig", "alg": "RS256"}

    def signed(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self.key, "RS256", headers={"kid": "one"})

    def approve(self, url: str) -> dict[str, str]:
        """The person signs in at the page KubeiQ sent them to: what comes back to KubeiQ."""
        assert url.startswith(f"{self.issuer}/authorize?")
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert query["response_type"] == "code" and query["code_challenge_method"] == "S256"
        assert query["client_id"] == CLIENT_ID and "openid" in query["scope"].split()
        code = secrets.token_urlsafe(16)
        self.codes[code] = query
        return {"code": code, "state": query["state"]}

    def exchange(self, form: dict[str, str], authorization: str) -> tuple[int, dict[str, Any]]:
        query = self.codes.pop(form.get("code", ""), None)
        user, _, password = base64.b64decode(authorization[6:]).decode().partition(":")
        challenge = _b64(hashlib.sha256(form["code_verifier"].encode()).digest())
        if (
            query is None
            or (unquote(user), unquote(password)) != (CLIENT_ID, CLIENT_SECRET)
            or challenge != query["code_challenge"]
            or form["redirect_uri"] != query["redirect_uri"]
        ):
            return 400, {"error": "invalid_grant"}
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "person-1",
            "iat": now,
            "exp": now + 300,
            "nonce": query["nonce"],
            "email": "alice@acme.io",
            "email_verified": True,
            "groups": ["kubeiq-viewers"],
        } | self.claims
        for name in self.without:
            claims.pop(name, None)
        return 200, {"id_token": self.sign(claims), "access_token": "unused"}
