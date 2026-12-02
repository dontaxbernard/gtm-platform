"""Fetch open roles from public applicant-tracking-system job boards (no API keys needed).

Greenhouse, Lever and Ashby each publish a read-only JSON feed per company. Each fetcher turns
that company's feed into a list of `Role` dicts with the same fields, so filtering and the
hunters never care which board a role came from.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

Role = dict[str, Any]
Fetch = Callable[[str], Any]

USER_AGENT = "jobhunt-fetcher/0.1"
TIMEOUT_S = 20

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
}


def http_get_json(url: str) -> Any:
    """GET a JSON document over HTTPS. Refuses any other scheme."""
    if urllib.parse.urlparse(url).scheme != "https":
        raise ValueError(f"refusing non-https url: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # nosec B310: scheme checked above
        return json.loads(resp.read().decode("utf-8"))


def _iso(value: Any) -> str | None:
    """Board timestamps come as ISO strings (Greenhouse, Ashby) or epoch milliseconds (Lever)."""
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, tz=UTC).isoformat()
    return str(value)


def _role(ats: str, slug: str, company: str, raw_id: Any, **fields: Any) -> Role:
    location = (fields.get("location") or "").strip()
    remote = bool(fields.get("remote")) or "remote" in location.lower()
    return {
        "id": f"{ats}:{slug}:{raw_id}",
        "company": company,
        "ats": ats,
        "slug": slug,
        "title": (fields.get("title") or "").strip(),
        "location": location,
        "remote": remote,
        "url": fields.get("url") or "",
        "posted_at": _iso(fields.get("posted_at")),
        "comp": fields.get("comp"),
    }


def parse_greenhouse(data: dict[str, Any], slug: str, company: str) -> list[Role]:
    return [
        _role(
            "greenhouse", slug, company, j.get("id"),
            title=j.get("title"),
            location=(j.get("location") or {}).get("name"),
            url=j.get("absolute_url"),
            posted_at=j.get("first_published") or j.get("updated_at"),
        )
        for j in data.get("jobs", [])
    ]


def parse_lever(data: list[dict[str, Any]], slug: str, company: str) -> list[Role]:
    roles = []
    for j in data:
        cats = j.get("categories") or {}
        rng = j.get("salaryRange") or {}
        comp = f"{rng.get('min')}-{rng.get('max')} {rng.get('currency', '')}".strip() if rng else None
        roles.append(
            _role(
                "lever", slug, company, j.get("id"),
                title=j.get("text"),
                location=cats.get("location"),
                remote=j.get("workplaceType") == "remote",
                url=j.get("hostedUrl"),
                posted_at=j.get("createdAt"),
                comp=comp,
            )
        )
    return roles


def parse_ashby(data: dict[str, Any], slug: str, company: str) -> list[Role]:
    roles = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        others = [s.get("location", "") for s in j.get("secondaryLocations") or []]
        location = " / ".join(x for x in [j.get("location") or "", *others] if x)
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        roles.append(
            _role(
                "ashby", slug, company, j.get("id"),
                title=j.get("title"),
                location=location,
                remote=bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
                url=j.get("jobUrl"),
                posted_at=j.get("publishedAt"),
                comp=comp,
            )
        )
    return roles


PARSERS: dict[str, Callable[[Any, str, str], list[Role]]] = {
    "greenhouse": parse_greenhouse,
    "lever": parse_lever,
    "ashby": parse_ashby,
}


def fetch_board(ats: str, slug: str, company: str, get: Fetch = http_get_json) -> list[Role]:
    """All open roles on one company's board. Raises on network or unknown-board errors."""
    if ats not in PARSERS:
        raise ValueError(f"unknown ats {ats!r}; expected one of {sorted(PARSERS)}")
    url = URLS[ats].format(slug=urllib.parse.quote(slug, safe=""))
    return PARSERS[ats](get(url), slug, company)
