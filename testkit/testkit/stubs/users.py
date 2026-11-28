"""users, as far as another service can tell: an HTTP server publishing a key set.

The only stand-in for users. A consumer fetches signing keys over real HTTP, so
this sits on the network, not inside the consumer's code, and everything the
consumer does with the answer runs unpatched.

users owns it: users' own suite asks this and the real users the same question
and fails if the answers differ in shape (users/tests/test_stand_in.py). A
consumer that needs users to behave differently changes this, and users' suite
says whether users really does.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from jwt.algorithms import RSAAlgorithm

JWKS_PATH = "/.well-known/jwks.json"  # users' real route


class UsersStub:
    def __init__(self) -> None:
        self.jwks: Dict[str, Any] = {"keys": []}
        self.requests = 0  # trips to the key set; a test can assert one did not happen
        self.port = 0
        self._server: Optional[ThreadingHTTPServer] = None

    def publish(self, public_key: Any, *, kid: str) -> None:
        """Publish one RSA public key, shaped as users shapes its own."""
        jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
        self.jwks = {"keys": [{**jwk, "kid": kid, "use": "sig", "alg": "RS256"}]}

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
