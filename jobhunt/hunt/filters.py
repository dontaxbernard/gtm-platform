"""Keep only roles that match a track (GTM Engineer or SDR/BDR) and a target location, then pre-score them.

The pre-score is a cheap, explainable sort order for the hunters. The Fit Scorer agent replaces it
with a judgment against the candidate profile.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any

Role = dict[str, Any]


def _compile(patterns: list[str]) -> re.Pattern[str] | None:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE) if patterns else None


def classify_track(title: str, tracks: dict[str, Any]) -> str | None:
    """First track whose include patterns match the title and whose exclude patterns do not."""
    for name, spec in tracks.items():
        inc = _compile(spec.get("include", []))
        exc = _compile(spec.get("exclude", []))
        if inc and inc.search(title) and not (exc and exc.search(title)):
            return str(name)
    return None


def match_location(role: Role, locations: dict[str, list[str]]) -> str | None:
    """Name of the first target location whose aliases appear in the role's location, else None."""
    text = role.get("location", "").lower()
    for name, aliases in locations.items():
        if name == "Remote":
            if role.get("remote") and not _non_us_remote(text):
                return name
            continue
        if any(a.lower() in text for a in aliases):
            return name
    return None


_NON_US = re.compile(r"\b(emea|europe|uk|united kingdom|india|apac|canada|germany|london|latam|brazil|australia)\b")


def _non_us_remote(text: str) -> bool:
    return bool(_NON_US.search(text)) and not re.search(r"\b(us|usa|united states|americas|north america)\b", text)


def months_since(iso_day: str | None, today: date) -> float | None:
    if not iso_day:
        return None
    d = date.fromisoformat(iso_day[:10])
    return (today - d).days / 30.44


def prescore(role: Role, company: dict[str, Any], targets: dict[str, Any], today: date) -> int:
    """0-100 sort score: track, funding recency, location preference, freshness of the posting."""
    weights = targets["prescore"]
    score = weights["track"].get(role.get("track"), 0)
    funded = months_since(company.get("last_round_date"), today)
    if funded is not None and funded <= targets["funding_window_months"]:
        score += weights["funded_in_window"]
    if company.get("tier") == "established":
        score += weights["established"]
    score += weights["location"].get(role.get("geo"), 0)
    if role.get("posted_at"):
        posted = datetime.fromisoformat(str(role["posted_at"]).replace("Z", "+00:00"))
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=UTC)
        if (datetime.combine(today, datetime.min.time(), UTC) - posted).days <= weights["fresh_days"]:
            score += weights["fresh"]
    return int(min(score, 100))


def keep(roles: list[Role], company: dict[str, Any], targets: dict[str, Any], today: date) -> list[Role]:
    """Roles on the right track and in a target location, each tagged with track, geo and prescore."""
    kept = []
    allowed_tracks = company.get("tracks") or list(targets["tracks"])
    for role in roles:
        track = classify_track(role["title"], targets["tracks"])
        if track is None or track not in allowed_tracks:
            continue
        geo = match_location(role, targets["locations"])
        if geo is None:
            continue
        tagged = {**role, "track": track, "geo": geo}
        tagged["prescore"] = prescore(tagged, company, targets, today)
        kept.append(tagged)
    return kept
