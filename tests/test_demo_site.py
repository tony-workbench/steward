"""The static demo site (docs/demo): the week picture is the app's own page, script and style, its data is
what scripts/export_demo_site.py writes from a sandbox week, and every file the pages load is beside them."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "docs" / "demo"
UI = ROOT / "src" / "steward" / "ui"


def exporter():
    spec = importlib.util.spec_from_file_location("export_demo_site", ROOT / "scripts" / "export_demo_site.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_app_files_on_the_demo_are_the_apps_own():
    ex = exporter()
    for name in ex.SHIPPED:
        assert (DEMO / name).read_bytes() == (UI / name).read_bytes(), f"{name}: run the exporter with --week-only"
    assert (DEMO / "week.html").read_text() == ex.week_page((UI / "index.html").read_text())


def story_shape(got: dict) -> dict:
    """The week without what differs from run to run (event and negotiation ids)."""
    story = got["/api/v1/story"]
    return {
        "beats": [(b["at"], b["kind"], b.get("pile"), b["who"], b["text"],
                   [(c["op"], c["who"], c.get("start")) for c in b["calendar"]]) for b in story["beats"]],
        "totals": story["totals"],
        "calendar": sorted((c["kind"], c["start"], c["with"], c["state"]) for c in got["/api/v1/calendar"]["calendar"]),
        "today": got["/api/v1/calendar"]["today"],
        "rest": [got[p] for p in ("/api/v1/outbox", "/api/v1/requests", "/api/v1/questions", "/api/v1/status")],
    }


def test_the_week_data_is_what_the_exporter_writes(tmp_path):
    ex = exporter()
    text = (DEMO / "week.json").read_text()
    ex.check(text)  # reserved addresses only, no local path, no token
    kept = json.loads(text)
    assert set(kept["get"]) == set(ex.WEEK_GETS)
    fresh = ex.masked(ex.week_answers(tmp_path / "sim-week"))
    assert story_shape(kept["get"]) == story_shape(fresh)
    story = kept["get"]["/api/v1/story"]
    assert story["beats"] and story["totals"]["emails"] == sum(b["kind"] == "email" for b in story["beats"])


def test_the_demo_pages_load_only_files_beside_them():
    for page in ("index.html", "week.html"):
        html = (DEMO / page).read_text()
        loaded = re.findall(r"<script[^>]*\bsrc=\"([^\"]*)\"", html) + re.findall(r"<iframe[^>]*\bsrc=\"([^\"]*)\"", html) \
            + re.findall(r"<img[^>]*\bsrc=\"([^\"]*)\"", html) + re.findall(r"<link[^>]*\bhref=\"([^\"]*)\"", html)
        assert loaded, page
        for ref in loaded:
            assert re.fullmatch(r"[\w.-]+", ref) and (DEMO / ref).is_file(), f"{page} loads {ref}"
    # the scripts written for the demo ask for nothing outside the folder either
    for name in ("demo.js", "away.js", "week-demo.js"):
        js = (DEMO / name).read_text().replace("http://www.w3.org/2000/svg", "")  # the SVG namespace, a name not an address
        assert not re.search(r"https?://|[\"'`]//", js), name
        asked = set(re.findall(r"[fF]etch\(\"([^\"]+)\"", js))  # "/api/..." is the app's own call, answered in the page
        assert {a for a in asked if not a.startswith("/api/")} <= {"data.json", "week.json"}, name


def test_the_static_week_never_writes():
    js = (DEMO / "week-demo.js").read_text()
    assert 'if (method !== "GET") return reply(405' in js  # every POST the week screen can make is refused
    css = (DEMO / "week-demo.css").read_text()
    assert "#week-ring" in css and "#week-bell" in css  # the two parts that only write are put away
