"""Job-hunt helpers: board parsing, filtering, the GO gate and the private workspace.

Board payloads below follow each ATS's public API shape; companies and roles are fictional.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobhunt.hunt import ats, cli, filters, store

TODAY = date(2026, 12, 2)
TARGETS = cli.load_yaml(cli.CONFIG / "targets.yaml")

GREENHOUSE = {"jobs": [
    {"id": 1, "title": "GTM Engineer", "location": {"name": "San Francisco, CA"},
     "absolute_url": "https://example.test/1", "first_published": "2026-11-30T10:00:00-08:00"},
    {"id": 2, "title": "Sales Development Representative", "location": {"name": "Remote - US"},
     "absolute_url": "https://example.test/2", "updated_at": "2026-10-01T00:00:00Z"},
    {"id": 3, "title": "Sales Development Manager", "location": {"name": "San Francisco"},
     "absolute_url": "https://example.test/3"},
    {"id": 4, "title": "Business Development Representative", "location": {"name": "Remote - EMEA"},
     "absolute_url": "https://example.test/4"},
    {"id": 5, "title": "Software Engineer", "location": {"name": "San Diego"}, "absolute_url": "https://example.test/5"},
    {"id": 6, "title": "BDR", "location": {"name": "New York, NY"}, "absolute_url": "https://example.test/6"},
]}
LEVER = [{"id": "a1", "text": "Growth Engineer", "categories": {"location": "Los Angeles, CA"},
          "workplaceType": "hybrid", "hostedUrl": "https://example.test/a1", "createdAt": 1764547200000,
          "salaryRange": {"min": 140000, "max": 170000, "currency": "USD"}},
         {"id": "a2", "text": "SDR", "categories": {}, "workplaceType": "remote", "hostedUrl": "https://example.test/a2"}]
ASHBY = {"jobs": [
    {"id": "x", "title": "Founding GTM Engineer", "location": "New York", "secondaryLocations": [{"location": "Remote (US)"}],
     "isRemote": True, "jobUrl": "https://example.test/x", "publishedAt": "2026-11-29T00:00:00Z",
     "compensation": {"compensationTierSummary": "$150K - $180K"}},
    {"id": "y", "title": "GTM Engineer", "location": "San Diego", "isListed": False, "jobUrl": "https://example.test/y"},
]}


def test_each_board_parses_to_the_same_fields() -> None:
    gh = ats.parse_greenhouse(GREENHOUSE, "acme", "Acme")
    lv = ats.parse_lever(LEVER, "beta", "Beta")
    ab = ats.parse_ashby(ASHBY, "gamma", "Gamma")
    assert len(gh) == 6 and len(lv) == 2 and len(ab) == 1  # unlisted Ashby job dropped
    assert {*gh[0]} == {*lv[0]} == {*ab[0]}
    assert gh[0]["id"] == "greenhouse:acme:1" and gh[1]["remote"] is True
    assert lv[0]["posted_at"].startswith("2025-12-01") and lv[0]["comp"] == "140000-170000 USD"
    assert lv[1]["remote"] is True and lv[1]["posted_at"] is None
    assert ab[0]["location"] == "New York / Remote (US)" and ab[0]["comp"] == "$150K - $180K"


def test_fetch_board_builds_the_url_and_refuses_unknown_boards() -> None:
    seen: list[str] = []

    def fake(url: str) -> Any:
        seen.append(url)
        return {"jobs": []}

    assert ats.fetch_board("ashby", "a b", "A", fake) == []
    assert seen == ["https://api.ashbyhq.com/posting-api/job-board/a%20b?includeCompensation=true"]
    with pytest.raises(ValueError, match="unknown ats"):
        ats.fetch_board("workday", "x", "X", fake)


def test_http_get_refuses_non_https() -> None:
    with pytest.raises(ValueError, match="non-https"):
        ats.http_get_json("http://example.test/jobs")


@pytest.mark.parametrize(("title", "track"), [
    ("GTM Engineer", "gtme"), ("Go-To-Market Engineer", "gtme"), ("Senior Growth Engineer", "gtme"),
    ("RevOps Engineer", "gtme"), ("Head of GTM Engineering", None), ("Sales Development Representative", "sdr"),
    ("Enterprise BDR", "sdr"), ("SDR Team Lead", None), ("Account Executive", None), ("BDR, DACH", None),
])
def test_titles_land_on_the_right_track(title: str, track: str | None) -> None:
    assert filters.classify_track(title, TARGETS["tracks"]) == track


def test_keep_filters_track_and_location_and_tags_roles() -> None:
    company = {"tier": "startup", "last_round_date": "2026-06-15"}
    kept = filters.keep(ats.parse_greenhouse(GREENHOUSE, "acme", "Acme"), company, TARGETS, TODAY)
    assert [(r["title"], r["geo"]) for r in kept] == [
        ("GTM Engineer", "San Francisco"), ("Sales Development Representative", "Remote")]
    gtme, sdr = kept
    assert gtme["prescore"] == 50 + 20 + 10 + 10  # track, funded in window, SF, posted 2 days ago
    assert sdr["prescore"] == 30 + 20 + 10  # stale posting
    only_gtme = filters.keep(ats.parse_greenhouse(GREENHOUSE, "acme", "Acme"), {"tracks": ["gtme"]}, TARGETS, TODAY)
    assert [r["track"] for r in only_gtme] == ["gtme"]


def test_old_rounds_and_established_companies_score_differently() -> None:
    role = {"track": "sdr", "geo": "Los Angeles", "posted_at": "2026-12-01"}
    assert filters.prescore(role, {"last_round_date": "2025-01-01"}, TARGETS, TODAY) == 30 + 8 + 10
    assert filters.prescore(role, {"tier": "established"}, TARGETS, TODAY) == 30 + 15 + 8 + 10
    assert filters.months_since(None, TODAY) is None


def test_us_remote_is_kept_but_foreign_remote_is_not() -> None:
    locs = TARGETS["locations"]
    assert filters.match_location({"location": "Remote - Americas", "remote": True}, locs) == "Remote"
    assert filters.match_location({"location": "Remote, UK", "remote": True}, locs) is None
    assert filters.match_location({"location": "Santa Monica, CA", "remote": False}, locs) == "Los Angeles"


def test_init_creates_workspace_and_never_overwrites(tmp_path: Path) -> None:
    made = store.init(tmp_path)
    assert "profile/resume.md" in made and "data/roles.jsonl" in made
    (tmp_path / "profile" / "resume.md").write_text("mine")
    assert store.init(tmp_path) == []
    assert (tmp_path / "profile" / "resume.md").read_text() == "mine"


def test_append_new_skips_known_ids_and_bad_lines_are_reported(tmp_path: Path) -> None:
    f = tmp_path / "roles.jsonl"
    assert len(store.append_new(f, [{"id": "a"}, {"id": "a"}, {"id": "b"}], "first_seen", "2026-12-02")) == 2
    assert store.append_new(f, [{"id": "b"}], "first_seen", "2026-12-03") == []
    assert store.read_jsonl(f)[0] == {"id": "a", "first_seen": "2026-12-02"}
    f.write_text('{"id": "a"}\nnot json\n')
    with pytest.raises(ValueError, match=r"roles.jsonl:2"):
        store.read_jsonl(f)


def test_workspace_defaults_to_the_ignored_private_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("JOBHUNT_HOME", raising=False)
    assert store.home() == store.PKG / "private"
    monkeypatch.setenv("JOBHUNT_HOME", str(tmp_path))
    assert store.home() == tmp_path.resolve()
    gitignore = (store.PKG.parent / ".gitignore").read_text()
    assert "jobhunt/private/" in gitignore


@pytest.fixture
def ws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("JOBHUNT_HOME", str(tmp_path))
    assert cli.main(["init"], TODAY) == 0
    return tmp_path


def test_fetch_refuses_until_go(ws: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["fetch"], TODAY) == 2
    assert "paused" in capsys.readouterr().err
    assert store.read_jsonl(ws / "data" / "roles.jsonl") == []


def test_go_fetch_status_pause(ws: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (ws / "data" / "companies.jsonl").write_text(json.dumps(
        {"id": "beta.test", "name": "Beta", "tier": "startup", "ats": "lever", "slug": "beta",
         "last_round_date": "2026-09-01", "sources": ["https://example.test/news"]}) + "\n"
        + json.dumps({"id": "nob.test", "name": "NoBoard", "tier": "startup", "sources": ["https://x.test"]}) + "\n")
    monkeypatch.setattr(cli, "load_yaml", lambda p: TARGETS if p.name == "targets.yaml" else {"companies": [
        {"name": "Acme", "ats": "greenhouse", "slug": "acme", "tier": "established"},
        {"name": "Down", "ats": "ashby", "slug": "down", "tier": "established"}]})

    def fake_get(url: str) -> Any:
        if "down" in url:
            raise OSError("404")
        return LEVER if "lever" in url else GREENHOUSE

    assert cli.main(["go"], TODAY) == 0
    assert cli.cmd_fetch(ws, TODAY, fake_get) == 0
    roles = store.read_jsonl(ws / "data" / "roles.jsonl")
    assert sorted(r["company"] for r in roles) == ["Acme", "Acme", "Beta", "Beta"]
    raw = json.loads((ws / "data" / "raw" / "2026-12-02.json").read_text())
    assert raw["matched"] == 4 and len(raw["errors"]) == 1 and "Down" in raw["errors"][0]
    assert cli.cmd_fetch(ws, TODAY, fake_get) == 0  # second run: nothing new
    assert "0 new" in capsys.readouterr().out
    assert cli.main(["status"], TODAY) == 0
    assert "GO: yes" in capsys.readouterr().out
    assert cli.main(["pause"], TODAY) == 0
    assert not store.go_flag(ws).exists()


def test_seed_boards_and_hunters_are_well_formed() -> None:
    seeds = cli.load_yaml(cli.CONFIG / "boards.yaml")["companies"]
    assert seeds and all(c["ats"] in ats.PARSERS and c["slug"] and c["tier"] in {"startup", "established"} for c in seeds)
    agents = sorted((store.PKG / ".claude" / "agents").glob("*.md"))
    assert len(agents) == 10
    for a in agents:
        head = a.read_text().split("---")[1]
        assert f"name: {a.stem}" in head and "description:" in head and "tools:" in head
    for schema in (store.PKG / "schemas").glob("*.json"):
        json.loads(schema.read_text())
