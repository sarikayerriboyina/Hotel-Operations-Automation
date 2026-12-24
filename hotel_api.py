"""Small, rate-limited API client; standard library only."""
import json
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

BASE = "https://ai-interview.azzurrohotels.com/api/hotel/v1"

class APIError(Exception):
    def __init__(self, message, ambiguous=False):
        super().__init__(message)
        self.ambiguous = ambiguous

class HotelAPI:
    def __init__(self, key, base=BASE):
        self.key = key
        self.base = base.rstrip("/")
        self.last_request = 0.0
        self.hotel_time = "06:00"

    def call(self, method, path, body=None, params=None):
        # 4 requests/second maximum, with spacing (server permits 5).
        # GET is safe to retry; never blindly replay an ambiguous POST.
        url = self.base + "/" + path.lstrip("/")
        if params:
            url += "?" + urlencode(params)
        for attempt in range(3):
            time.sleep(max(0, self.last_request + 0.26 - time.monotonic()))
            self.last_request = time.monotonic()
            req = Request(url, method=method, headers={
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json", "Accept": "application/json"
            }, data=json.dumps(body).encode("utf-8") if body is not None else None)
            try:
                with urlopen(req, timeout=3) as response:
                    result = json.loads(response.read().decode("utf-8"))
                if not isinstance(result, dict):
                    raise APIError("Unexpected response shape", method == "POST")
                self.hotel_time = result.get("hotel_time", self.hotel_time)
                if result.get("success") is False or result.get("ok") is False or result.get("error"):
                    raise APIError("API rejected request: " + str(result.get("error", result.get("message", "unspecified")))[:200])
                return result
            except HTTPError as exc:
                # 429 is an explicit rejection; replay after backoff.
                if exc.code == 429 and attempt < 2:
                    try:
                        delay = float(exc.headers.get("Retry-After", "1"))
                    except (ValueError, TypeError):
                        delay = 1
                    time.sleep(min(max(delay, 1), 15))
                    continue
                if method == "GET" and exc.code >= 500 and attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise APIError(f"HTTP {exc.code} on {method} /{path.split('?')[0]}", method == "POST" and exc.code >= 500) from None
            except (URLError, TimeoutError, OSError, ValueError):
                if method == "GET" and attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise APIError(f"Network or JSON failure on {method} /{path}", method == "POST") from None
        raise APIError("Rate limit exhausted")

    def get(self, path, params=None):
        return self.call("GET", path, params=params)

    def post(self, path, body):
        return self.call("POST", path, body=body)
