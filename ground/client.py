"""Small HTTP client that encodes the protocol's retry rules.

GETs, ws-ticket and keyed action posts retry. Paid test-stand runs never do.
"""
import gzip
import json
import time
import urllib.error
import urllib.request

from . import config

RETRY_STATUS = {429, 502, 503, 504}
BACKOFF = (0.35, 0.8, 1.6)


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the bearer token to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, token=None, base=config.BASE_URL):
        self._token, self.base = token or config.token(), base
        self._opener = urllib.request.build_opener(_NoRedirect)

    def redact(self, text: str) -> str:
        return text.replace(self._token, "[REDACTED]")

    def request(self, method, path, body=None, retry=False, timeout=15):
        data = None if body is None else json.dumps(body).encode()
        if method == "POST" and data is None:
            data = b""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept-Encoding": "gzip",
            "Content-Type": "application/json",
            "X-Spacerace-Source": "daemon",
        }
        for delay in (*(BACKOFF if retry else ()), None):
            req = urllib.request.Request(self.base + path, data, headers, method=method)
            try:
                with self._opener.open(req, timeout=timeout) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(self.redact(raw.decode()))
            except urllib.error.HTTPError as err:
                raw = err.read()
                if err.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                if err.code not in RETRY_STATUS or delay is None:
                    raise ApiError(err.code, self.redact(raw.decode(errors="replace"))) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if delay is None:
                    raise
            time.sleep(delay)

    def get(self, path):
        return self.request("GET", path, retry=True)

    def whoami(self):
        return self.get("/v1/company/whoami")

    def ws_ticket(self):
        return self.request("POST", "/v1/company/ws-ticket", retry=True)["ticket"]

    def stream(self, after_seq, limit=1000):
        return self.get(f"/v1/company/stream?after_seq={after_seq}&limit={limit}")

    def submit(self, actions, idempotency_key):
        if not idempotency_key:
            raise ValueError("idempotency_key is mandatory")
        if not 1 <= len(actions) <= 64:
            raise ValueError("a batch holds 1..64 actions")
        return self.request("POST", "/v1/company/actions",
                            {"actions": actions, "idempotency_key": idempotency_key}, retry=True)

    def qualify_flight(self, body):
        """PAID: $2,000 a run. Deliberately not retried."""
        return self.request("POST", "/v1/company/test-stand/flight", body, timeout=60)

    def qualify_autonomy(self, body):
        """PAID: $750 a run. Deliberately not retried."""
        return self.request("POST", "/v1/company/test-stand/autonomy", body, timeout=60)
