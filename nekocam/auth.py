"""Single-password login with signed session cookies (stdlib only).

Set or change the password:  .venv/bin/python -m nekocam.auth DATA_DIR
Changing the password invalidates all existing sessions.
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path

COOKIE = "nekocam_session"
SESSION_DAYS = 30
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


class Auth:
    def __init__(self, data_dir: Path):
        self.pw_file = data_dir / "auth.json"
        self.key_file = data_dir / "secret.key"
        if not self.key_file.exists():
            _write_private(self.key_file, secrets.token_bytes(32))
        self._key = self.key_file.read_bytes()
        self._fails: dict[str, list[float]] = {}

    @property
    def configured(self) -> bool:
        return self.pw_file.exists()

    def _record(self) -> dict:
        return json.loads(self.pw_file.read_text())

    def set_password(self, password: str) -> None:
        salt = secrets.token_bytes(16)
        h = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
        _write_private(self.pw_file, json.dumps({"salt": _b64(salt), "hash": _b64(h)}).encode())

    def check_password(self, password: str) -> bool:
        if not self.configured:
            return False
        rec = self._record()
        h = hashlib.scrypt(password.encode(), salt=_unb64(rec["salt"]), **SCRYPT)
        return hmac.compare_digest(h, _unb64(rec["hash"]))

    # -- rate limiting: max 5 failures per 10 minutes per client -------------

    def blocked(self, client: str) -> bool:
        now = time.time()
        fails = [t for t in self._fails.get(client, []) if now - t < 600]
        self._fails[client] = fails
        return len(fails) >= 5

    def failed(self, client: str) -> None:
        self._fails.setdefault(client, []).append(time.time())

    # -- sessions ------------------------------------------------------------

    def _sign_key(self) -> bytes:
        # Bound to the password hash: changing the password logs everyone out.
        pw = self._record()["hash"] if self.configured else ""
        return hmac.new(self._key, pw.encode(), hashlib.sha256).digest()

    def make_session(self) -> str:
        payload = _b64(json.dumps({"exp": int(time.time()) + SESSION_DAYS * 86400}).encode())
        sig = _b64(hmac.new(self._sign_key(), payload.encode(), hashlib.sha256).digest())
        return f"{payload}.{sig}"

    def valid_session(self, token: str | None) -> bool:
        if not token or "." not in token or not self.configured:
            return False
        payload, sig = token.rsplit(".", 1)
        good = _b64(hmac.new(self._sign_key(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return False
        try:
            return json.loads(_unb64(payload))["exp"] > time.time()
        except (ValueError, KeyError):
            return False


def main() -> None:
    data_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "data")
    pw = getpass.getpass("New password: ")
    if len(pw) < 8:
        sys.exit("Use at least 8 characters.")
    if pw != getpass.getpass("Repeat: "):
        sys.exit("Passwords do not match.")
    Auth(data_dir).set_password(pw)
    print(f"Password saved to {data_dir / 'auth.json'}. Existing sessions are now invalid.")


if __name__ == "__main__":
    main()
