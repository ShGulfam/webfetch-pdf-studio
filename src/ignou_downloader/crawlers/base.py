"""Shared HTTP client, thread-safe sessions, URL helpers, and language detection."""

from __future__ import annotations

import re
import threading
import time
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import certifi
import requests
import urllib3
from requests.adapters import HTTPAdapter

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

LogCallback = Callable[[str], None] | None


def safe_name(text: str, max_len: int = 90) -> str:
    """Sanitize a string into a Windows-safe path component."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or "download"


def is_valid_http_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url).strip())
        return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def is_egyankosh_url(url: str) -> bool:
    low = str(url).lower()
    return "egyankosh.ac.in" in low or "/handle/123456789/" in low


def detect_site_mode(url: str, requested: str = "auto") -> str:
    mode = (requested or "auto").strip().lower()
    if mode != "auto":
        return mode
    if is_egyankosh_url(url):
        return "egyankosh"
    return "generic_site"


def infer_source_label(url: str, explicit_label: str = "") -> str:
    if explicit_label.strip():
        return safe_name(explicit_label.strip(), max_len=60)
    if is_egyankosh_url(url):
        return "IGNOU"
    host = urlparse(url).netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return safe_name(host or "Other_Sites", max_len=60)


def is_hindi_text(text: str) -> bool:
    """Detect Devanagari script or explicit Hindi markers."""
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return True
    low = text.lower()
    return "hindi" in low or "(hin)" in low or "[hindi]" in low


def detect_language(text: str) -> str:
    return "Hindi" if is_hindi_text(text) else "English"


def normalize_url(url: str, drop_params: tuple[str, ...] = ("author_page", "subject_page")) -> str:
    """Canonicalize URL by removing fragments, jsessionid, redundant slashes, and noisy query parameters."""
    raw = str(url).split("#", 1)[0].strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if netloc in ("egyankosh.ac.in", "www.egyankosh.ac.in") and scheme == "http":
        scheme = "https"

    # Strip DSpace ;jsessionid=... path/params noise and collapse duplicate slashes
    path = re.sub(r";jsessionid=[^/?#]*", "", parsed.path or "", flags=re.IGNORECASE)
    path = re.sub(r"/{2,}", "/", path)
    params = "" if parsed.params.lower().startswith("jsessionid=") else parsed.params

    if parsed.query and drop_params:
        pairs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not any(k.startswith(prefix) for prefix in drop_params)
        ]
        query = urlencode(pairs, doseq=True)
    else:
        query = parsed.query if parsed.query else ""

    parsed = parsed._replace(scheme=scheme, netloc=netloc, path=path, params=params, query=query)
    out = urlunparse(parsed)
    return out.rstrip("?")


class RobotsCache:
    """Thread-safe robots.txt cache for polite generic crawling."""

    def __init__(self, user_agent: str) -> None:
        self._user_agent = user_agent
        self._lock = threading.Lock()
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str, client: "HttpClient") -> bool:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        with self._lock:
            if origin in self._cache:
                rp = self._cache[origin]
                return True if rp is None else rp.can_fetch(self._user_agent, url)

        robots_url = f"{origin}/robots.txt"
        rp_obj: RobotFileParser | None = None
        try:
            resp = client.get(robots_url, timeout=8, check_robots=False, retries=1)
            if resp.status_code == 200 and "<html" not in resp.text[:200].lower():
                rp_obj = RobotFileParser()
                rp_obj.parse(resp.text.splitlines())
        except Exception:
            rp_obj = None

        with self._lock:
            self._cache[origin] = rp_obj
        return True if rp_obj is None else rp_obj.can_fetch(self._user_agent, url)


class HttpClient:
    """Thread-safe HTTP client with retries, SSL control, and optional robots.txt support."""

    def __init__(
        self,
        verify_ssl: bool = False,
        timeout: int = 25,
        retries: int = 3,
        delay: float = 0.25,
        respect_robots: bool = True,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.verify_ssl = bool(verify_ssl)
        self.timeout = max(5, int(timeout))
        self.retries = max(0, int(retries))
        self.delay = max(0.0, float(delay))
        self.respect_robots = bool(respect_robots)
        self.headers = dict(DEFAULT_HEADERS)
        if headers:
            self.headers.update(headers)
        if not self.verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self._local = threading.local()
        self._robots = RobotsCache(self.headers["User-Agent"])

    def _get_session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(self.headers)
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            self._local.session = sess
        return sess

    def can_fetch(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        return self._robots.allowed(url, self)

    def get(
        self,
        url: str,
        *,
        stream: bool = False,
        timeout: int | None = None,
        retries: int | None = None,
        check_robots: bool = False,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        if check_robots and not self.can_fetch(url):
            raise PermissionError(f"Blocked by robots.txt: {url}")

        attempts = (self.retries if retries is None else retries) + 1
        req_timeout = timeout or self.timeout
        verify = certifi.where() if self.verify_ssl else False
        sess = self._get_session()

        last_exc: Exception | None = None
        for attempt in range(attempts):
            req_headers = dict(headers) if headers else {}
            if attempt >= 1:
                req_headers.setdefault("Connection", "close")
            try:
                resp = sess.get(
                    url,
                    stream=stream,
                    timeout=req_timeout,
                    verify=verify,
                    headers=req_headers or None,
                    allow_redirects=True,
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                    resp.close()
                    time.sleep(min(4.0, 0.5 * (2 ** attempt)))
                    continue
                return resp
            except (requests.RequestException, OSError) as exc:
                last_exc = exc
                if attempt < attempts - 1:
                    time.sleep(min(4.0, 0.5 * (2 ** attempt)))
                    continue
                raise
        assert last_exc is not None
        raise last_exc
