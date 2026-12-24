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
            + re.findall(r"<img[^>]*\bsrc=\"([^\"]*)\"", html) + re.findall(r"<link(?! rel=\"canonical\")[^>]*\bhref=\"([^\"]*)\"", html)  # canonical names the page, it loads nothing
        assert loaded, page
        for ref in loaded:
            assert re.fullmatch(r"[\w.-]+", ref) and (DEMO / ref).is_file(), f"{page} loads {ref}"
    # the scripts written for the demo ask for nothing outside the folder either
    for name in ("demo.js", "away.js", "week-demo.js"):
        js = (DEMO / name).read_text().replace("http://www.w3.org/2000/svg", "")  # the SVG namespace, a name not an address
        assert not re.search(r"https?://|[\"'`]//", js), name
        asked = set(re.findall(r"[fF]etch\(\"([^\"]+)\"", js))  # "/api/..." is the app's own call, answered in the page
        assert {a for a in asked if not a.startswith("/api/")} <= {"data.json", "week.json"}, name


def test_the_demo_pages_carry_a_content_policy_and_no_inline_code():
    ex = exporter()
    assert ex.WEEK_CSP in (DEMO / "week.html").read_text()
    for page in ("index.html", "week.html"):
        html = (DEMO / page).read_text()
        policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]*)"', html).group(1)
        assert "default-src 'none'" in policy and "unsafe-" not in policy and "http" not in policy, page
        # the policy would block these, so nothing may depend on them
        assert not re.search(r"<style|<script(?![^>]*\bsrc=)|\sstyle=|\son[a-z]+=\"", html), page


def test_the_static_week_never_writes():
    js = (DEMO / "week-demo.js").read_text()
    assert 'if (method !== "GET") return reply(405' in js  # every POST the week screen can make is refused
    css = (DEMO / "week-demo.css").read_text()
    assert "#week-ring" in css and "#week-bell" in css  # the two parts that only write are put away


def test_the_sample_pages_do_not_say_demo_or_show_a_date():
    """What a visitor reads: no "demo" in the pages' own words, and the stand-ins take calendar dates out
    of the run's text (a day reads as its weekday, a permission's end as the days left)."""
    for page in ("index.html", "week.html"):
        html = (DEMO / page).read_text()
        words = re.sub(r"<(script|style)[\s\S]*?</\1>|<!--[\s\S]*?-->", " ", html)
        shown = re.sub(r"<[^>]+>", " ", words) + " ".join(re.findall(r"(?:aria-label|title|content)=\"([^\"]*)\"", words))
        shown = re.sub(r"https://\S+", " ", shown)  # the site's own address has /demo/ in it
        assert not re.search(r"\bdemo\b", shown, re.I), f"{page}: {re.findall(r'.{30}demo.{30}', shown, re.I | re.S)}"
    for name in ("demo.js", "week-demo.js"):
        js = (DEMO / name).read_text()
        assert "window.STEWARD_NO_DATES = true" in js and "function noDates(" in js, name
        said = " ".join(re.findall(r"\"([^\"\n]* [^\"\n]*)\"", js))  # the sentences these stand-ins word themselves
        assert not re.search(r"\bdemo\b", said, re.I), name
    for name in ("inbox.js", "week.js"):  # the app's own scripts read the flag; without it they show the dates
        assert "STEWARD_NO_DATES" in (UI / name).read_text(), name


def test_the_letters_of_the_week_picture_stay_readable_on_a_phone():
    css = (ROOT / "src/steward/ui/app.css").read_text()
    phone, small = (float(n) for n in re.findall(r"\.wk\.narrow text:not\(\.big\) \{ font-size: ([\d.]+)px; \}", css))
    limit = int(re.search(r"@media \(max-width: (\d+)px\) \{\s*\.wk\.narrow text", css).group(1))
    # the picture is 420 units wide; the page leaves 28px beside it, and a 320px screen 266px inside the sample site's frame
    assert phone * (limit + 1 - 28) / 420 >= 12 and small * 266 / 420 >= 12
