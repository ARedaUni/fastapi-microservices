"""users, as far as another service can tell: it signs tokens and publishes the key.

The only stand-in for users. It does users' two halves of auth: mint() signs a
token the way users' /login does, and an HTTP server publishes the public key
at users' JWKS route. A consumer fetches the key over real HTTP and checks the
token with its own, unpatched code.

users owns it: users' own suite asks this and the real users the same
questions -- the key set, and a login token -- and fails if the answers differ
in shape (users/tests/test_stand_in.py). A consumer that needs users to behave
differently changes this, and users' suite says whether users really does.
"""

import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

JWKS_PATH = "/.well-known/jwks.json"  # users' real route


class UsersStub:
    issuer = "http://users.test"  # a consumer's JWT_ISSUER must match it
    kid = "stand-in-key"

    def __init__(self) -> None:
        # Made per process and never written anywhere: nothing to commit.
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.port = 0
        self._server: Optional[ThreadingHTTPServer] = None
        self.reset()

    def reset(self) -> None:
        """Publish only this stand-in's key, and forget every fetch so far."""
        jwk = RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        self.jwks: Dict[str, Any] = {
            "keys": [{**jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}]
        }
        self.requests = 0  # trips to the key set; a test can assert one did not happen

    def mint(
        self,
        *,
        sub: str = "1",
        aud: Any = "canvas",
        iss: Optional[str] = None,
        expires_in: timedelta = timedelta(minutes=10),
        key: Any = None,
        kid: Optional[str] = None,
    ) -> str:
        """A token as users' /login issues it: one audience, the service asked for.

        Every argument is a value a consumer's case may need to change -- an
        expired token, another audience or issuer, a key users never published
        (`key`), a kid it never published (`kid`). The shape is not one of them.
        """
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {
                "iss": iss or self.issuer,
                "sub": sub,
                "aud": aud,
                "iat": now,
                "exp": now + expires_in,
            },
            key=key or self._key,
            algorithm="RS256",
            headers={"kid": kid or self.kid},
        )

    @property
    def jwks_url(self) -> str:
        return f"http://127.0.0.1:{self.port}{JWKS_PATH}"

    def start(self) -> None:
        """Listen on the same port every time, so a restart is users coming back."""
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != JWKS_PATH:
                    self.send_error(404)
                    return
                stub.requests += 1
                body = json.dumps(stub.jwks).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        """users goes away: the port refuses connections until start()."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


users = UsersStub()
