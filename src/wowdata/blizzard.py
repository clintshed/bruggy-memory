"""Blizzard Game Data API client (layer B of docs/wow-data-sources.md).

Structured entity source: items, quests, creatures (NPCs), achievements,
professions, realms, talents. Credential-gated (OAuth ``client_credentials``
with ``BNET_CLIENT_ID`` / ``BNET_CLIENT_SECRET``); the team does not currently
hold those credentials, so the sync layer treats Blizzard as *optional* and
falls back to the seed fixture corpus (which is what the tests exercise).

Design notes (mirrors the pull layer's conventions):

* **Transport seam** — every request goes through ``transport(url, method,
  params, headers, body) -> (status_code, text)``. Tests inject a stub; the
  default transport is :mod:`httpx`. No test touches the network.
* **Token caching** — the OAuth token is fetched lazily and reused until ~60s
  before expiry.
* **Rate limits** — a minimum inter-request interval (default 110ms, well
  inside the documented 36,000 req/hour) plus retry-with-backoff on 429/5xx
  honoring ``Retry-After``.
* **Pagination** — index endpoints are walked page by page; ``_links.next``
  is followed when present.
* **Defensive parsing** — index payloads differ slightly per collection
  (``items`` vs ``wow`` vs a bare list); :func:`extract_index_page` handles
  the shapes we have seen and degrades gracefully on unknown ones.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

logger = logging.getLogger("wowdata.blizzard")

#: Region -> API host. Region is also part of the namespace suffix.
REGIONS = {
    "us": "us.api.blizzard.com",
    "eu": "eu.api.blizzard.com",
    "kr": "kr.api.blizzard.com",
    "tw": "tw.api.blizzard.com",
}

#: Collection -> data-api path segment. ``talent``/``profession`` live under
#: their own segments; unknown collections raise at call time.
COLLECTIONS = {
    "item": "item",
    "quest": "quest",
    "npc": "creature",
    "achievement": "achievement",
    "realm": "realm",
    "profession": "profession",
    "talent": "talent",
}

#: Endpoints that do not take a namespace (realms are global).
NO_NAMESPACE = {"realm"}

Transport = Callable[[str, str, Dict[str, str], Dict[str, str], Optional[str]], Tuple[int, str]]

DEFAULT_MIN_INTERVAL = 0.11  # seconds between requests (~9k/hr, under 36k/hr cap)
RETRY_STATUSES = {429, 500, 502, 503, 504}


class BlizzardError(Exception):
    """Base error for the Blizzard client."""


class BlizzardAuthError(BlizzardError):
    """OAuth token request failed (bad credentials / battle.net outage)."""


def default_transport(
    url: str, method: str, params: Dict[str, str], headers: Dict[str, str], body: Optional[str]
) -> Tuple[int, str]:
    """httpx-backed transport (production path)."""
    import httpx

    hdrs = {"Accept-Language": "en_US", "User-Agent": "bruggy-memory/wowdata"}
    hdrs.update(headers or {})
    if body is not None:
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    with httpx.Client(timeout=30.0) as client:
        resp = client.request(method, url, params=params or None, headers=hdrs, content=body)
        return resp.status_code, resp.text


@dataclass
class BlizzardClient:
    client_id: str
    client_secret: str
    region: str = "us"
    locale: str = "en_US"
    namespace: Optional[str] = None  # e.g. "dynamic-us"; derived from region if None
    transport: Transport = field(default=default_transport)
    min_interval: float = DEFAULT_MIN_INTERVAL
    max_retries: int = 5
    backoff_base: float = 1.5
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

    _token: Optional[str] = field(default=None, repr=False)
    _token_expiry: float = field(default=0.0, repr=False)
    _last_request: float = field(default=0.0, repr=False)

    def __post_init__(self) -> None:
        if self.region not in REGIONS:
            raise BlizzardError(f"unknown region {self.region!r} (expected one of {sorted(REGIONS)})")
        if self.namespace is None:
            self.namespace = f"dynamic-{self.region}"

    # ------------------------------------------------------------------ #
    # plumbing
    # ------------------------------------------------------------------ #
    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            self.sleep(wait)
        self._last_request = time.monotonic()

    def _request(
        self,
        url: str,
        method: str = "GET",
        params: Optional[Dict[str, str]] = None,
        auth: bool = True,
    ) -> Tuple[int, str]:
        """One request with throttling + retry/backoff. Returns (status, text)."""
        params = dict(params or {})
        last_status, last_text = 0, ""
        for attempt in range(self.max_retries + 1):
            self._throttle()
            headers: Dict[str, str] = {}
            if auth:
                headers["Authorization"] = f"Bearer {self.access_token()}"
            status, text = self.transport(url, method, params, headers, None)
            last_status, last_text = status, text
            if status in RETRY_STATUSES and attempt < self.max_retries:
                retry_after = self._retry_after_from(text)
                delay = retry_after if retry_after else min(self.backoff_base ** attempt, 30.0)
                logger.warning(
                    "blizzard %s %s -> %s; backing off %.1fs (attempt %d/%d)",
                    method, url, status, delay, attempt + 1, self.max_retries,
                )
                self.sleep(delay)
                continue
            return status, text
        return last_status, last_text

    @staticmethod
    def _retry_after_from(text: str) -> Optional[float]:
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return None
        if isinstance(data, dict):
            ra = data.get("retry_after") or data.get("Retry-After")
            if isinstance(ra, (int, float)) and ra > 0:
                return float(ra)
        return None

    # ------------------------------------------------------------------ #
    # auth
    # ------------------------------------------------------------------ #
    def access_token(self) -> str:
        """Cached OAuth2 client-credentials token (Basic auth per Blizzard docs)."""
        now = time.time()
        if self._token and now < self._token_expiry - 60:
            return self._token
        url = f"https://{self.region}.battle.net/oauth/token"
        import base64

        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        self._throttle()
        status, text = self.transport(
            url,
            "POST",
            {},
            {"Authorization": f"Basic {basic}"},
            "grant_type=client_credentials",
        )
        if status != 200:
            raise BlizzardAuthError(f"token request failed: HTTP {status}: {text[:200]}")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BlizzardAuthError(f"token response not JSON: {exc}") from exc
        token = data.get("access_token")
        if not token:
            raise BlizzardAuthError(f"token response missing access_token: {text[:200]}")
        self._token = token
        self._token_expiry = now + float(data.get("expires_in", 86400))
        return token

    # ------------------------------------------------------------------ #
    # endpoints
    # ------------------------------------------------------------------ #
    def _base_params(self) -> Dict[str, str]:
        p = {"locale": self.locale}
        return p

    def index(self, collection: str, page: int = 1) -> Tuple[List[Dict[str, Any]], int]:
        """Fetch one index page. Returns (records, page_count)."""
        seg = COLLECTIONS.get(collection)
        if not seg:
            raise BlizzardError(f"unknown collection {collection!r}")
        url = f"https://{REGIONS[self.region]}/data/wow/{seg}/index"
        params = self._base_params()
        if collection not in NO_NAMESPACE:
            params["namespace"] = self.namespace or ""
        params["page"] = str(page)
        status, text = self._request(url, params=params)
        if status == 404:
            raise BlizzardError(f"collection {collection!r} not available in region {self.region}")
        if status != 200:
            raise BlizzardError(f"index {collection} page {page} failed: HTTP {status}: {text[:200]}")
        return extract_index_page(json.loads(text))

    def iter_index(self, collection: str, max_pages: Optional[int] = None) -> Iterable[Dict[str, Any]]:
        """Walk every page of an index collection."""
        page, pages = 1, 1
        while page <= pages and (max_pages is None or page <= max_pages):
            records, page_count = self.index(collection, page)
            pages = max(page_count, page)
            yield from records
            if not records:
                break
            page += 1

    def detail(self, collection: str, external_id: str) -> Optional[Dict[str, Any]]:
        """Fetch one entity detail payload; None on 404."""
        seg = COLLECTIONS.get(collection)
        if not seg:
            raise BlizzardError(f"unknown collection {collection!r}")
        url = f"https://{REGIONS[self.region]}/data/wow/{seg}/{external_id}"
        params = self._base_params()
        if collection not in NO_NAMESPACE:
            params["namespace"] = self.namespace or ""
        status, text = self._request(url, params=params)
        if status == 404:
            return None
        if status != 200:
            raise BlizzardError(f"detail {collection}/{external_id} failed: HTTP {status}: {text[:200]}")
        return json.loads(text)


def extract_index_page(data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    """Normalize an index payload to (records, page_count).

    Blizzard index shapes vary by collection: some nest records under
    ``items``, others under ``wow``; page metadata lives in ``page_count``.
    Unknown shapes degrade to an empty list rather than raising.
    """
    if not isinstance(data, dict):
        return [], 1
    records: List[Dict[str, Any]] = []
    for key in ("items", "wow", "results", "data"):
        val = data.get(key)
        if isinstance(val, list):
            records = [r for r in val if isinstance(r, dict)]
            break
    page_count = data.get("page_count")
    try:
        page_count = int(page_count) if page_count is not None else 1
    except (TypeError, ValueError):
        page_count = 1
    return records, max(page_count, 1)


# --------------------------------------------------------------------------- #
# normalization: Blizzard payloads -> EntityRecord-shaped dicts
# --------------------------------------------------------------------------- #
def _link_id(link: Any) -> Optional[str]:
    """Pull the id out of a ``{_links: {href: ".../19019"}}`` structure."""
    if isinstance(link, dict):
        href = (link.get("_links") or {}).get("href") or ""
        if href:
            tail = href.rstrip("/").split("/")[-1].split("?")[0]
            if tail.isdigit():
                return tail
    return None


def normalize_blizzard(collection: str, detail: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert a Blizzard detail payload to a seed-format entity record dict.

    Returns None when the payload lacks a usable id/name (partial data is
    skipped, never journaled as an error — it's not a failure, just noise).
    """
    kind_map = {"item": "item", "quest": "quest", "creature": "npc", "npc": "npc",
                "achievement": "achievement", "realm": "realm",
                "profession": "profession", "talent": "talent"}
    kind = kind_map.get(collection)
    if not kind or not isinstance(detail, dict):
        return None
    external_id = str(detail.get("id") or "").strip()
    name = str(detail.get("name") or "").strip()
    if not external_id or not name:
        return None

    summary = ""
    for key in ("description", "title", "name"):  # quests carry description
        val = detail.get(key)
        if isinstance(val, str) and val.strip():
            summary = val.strip()
            break

    relations: List[Dict[str, str]] = []
    # Quests: reward items -> quest --reward--> item
    for key in ("reward_items", "rewards"):
        rewards = detail.get(key)
        if isinstance(rewards, list):
            for rw in rewards:
                if isinstance(rw, dict):
                    rid = _link_id(rw.get("item")) or str(rw.get("item_id") or rw.get("id") or "")
                    if rid:
                        relations.append(
                            {"rel_type": "reward", "dst_kind": "item", "dst_external_id": rid}
                        )
    # Items/quests may reference creatures via display links; shape-dependent,
    # left to future iterations (the fixture corpus carries the rich relations).

    url = ""
    href = (detail.get("_links") or {}).get("self", {})
    if isinstance(href, dict) and href.get("href"):
        url = href["href"]

    return {
        "kind": kind,
        "external_id": external_id,
        "name": name,
        "aliases": [],
        "summary": summary,
        "url": url,
        "payload": detail,
        "relations": relations,
    }