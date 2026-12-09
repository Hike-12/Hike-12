import json
from datetime import date, datetime, timezone
from itertools import combinations
from xml.etree import ElementTree as ET

import pytest

from scripts import build_svg as profile


def check_layout(svg):
    assert svg.tag == f"{{{profile.SVG_NS}}}svg"
    left, top, width, height = map(float, svg.attrib["viewBox"].split())
    assert (left, top) == (0, 0)
    for rect in svg.findall(".//{*}rect"):
        x, y, w, h = (float(rect.attrib[k]) for k in ("x", "y", "width", "height"))
        stroke = float(rect.get("stroke-width", 1)) / 2 if "stroke" in rect.attrib else 0
        assert 0 <= x - stroke <= x + w + stroke <= width
        assert 0 <= y - stroke <= y + h + stroke <= height
    for polygon in svg.findall(".//{*}polygon"):
        for point in polygon.attrib["points"].split():
            x, y = map(float, point.split(","))
            assert 0 <= x <= width and 0 <= y <= height

    boxes = []
    for label in svg.findall(".//{*}text"):
        x, y, size = (float(label.attrib[k]) for k in ("x", "y", "font-size"))
        assert label.get("lengthAdjust") == "spacingAndGlyphs"
        right = x + float(label.attrib["textLength"])
        top, bottom = y - size, y + size / 4
        assert 0 <= x < right <= width and 0 <= top < bottom <= height, label.text
        boxes.append((x, top, right, bottom))
    for (x1, y1, r1, b1), (x2, y2, r2, b2) in combinations(boxes, 2):
        assert r1 <= x2 or r2 <= x1 or b1 <= y2 or b2 <= y1


def test_checked_in_card_is_valid_and_rebuilds_offline():
    card = profile.OUTPUT.read_text(encoding="utf-8")
    svg = ET.fromstring(card)
    check_layout(svg)
    assert "Full-stack & Python tooling" in [label.text for label in svg.findall("{*}text")]
    snapshot = json.loads(svg.findtext("{*}metadata"))
    assert profile.render(profile.Stats(**snapshot)).decode() == card


def test_escaping_long_labels_and_proportional_bar():
    special = """A<&>"'"""
    long_name = "A long language <name> & more\x01"
    stats = profile.Stats(
        commits=999_999_999, contributions=1_999_999_999, current_streak=1,
        longest_streak=25, stars=0, public_repos=5, non_fork_repos=4,
        languages={special: 60, long_name: 25, "C": 10, "D": 3, "E": 2},
    )
    svg = ET.fromstring(profile.render(stats))
    check_layout(svg)
    labels = [label.text for label in svg.findall("{*}text")]
    assert f"{special} 60.0%" in labels
    assert "Other 5.0%" in labels
    assert long_name[:-1] + "� (25 bytes)" in [el.text for el in svg.findall(".//{*}title")]

    track, *segments = svg.findall(".//{*}g[@id='language-bar']/{*}rect")
    start = edge = int(track.attrib["x"])
    width = int(track.attrib["width"])
    assert len(segments) == 4
    for segment, fraction in zip(segments, (0.60, 0.25, 0.10, 0.05)):
        assert int(segment.attrib["x"]) == edge
        length = int(segment.attrib["width"])
        assert length == pytest.approx(width * fraction, abs=1)
        edge += length
    assert edge == start + width


def test_api_pages_bytes_and_streak_across_years(monkeypatch):
    def github(token, path, body=None):
        if path == "/users/Hike-12":
            return {"public_repos": 3}
        if path == "/repos/Hike-12/second/languages":
            return {"Python": 40, "C": 80}
        assert path == "/graphql"
        variables = body["variables"]
        if body["query"] == profile.REPOSITORIES:
            first = variables["cursor"] is None
            repo = {
                "nameWithOwner": "Hike-12/first" if first else "Hike-12/second",
                "stargazerCount": 4 if first else 5,
                "languages": {"totalCount": 1 if first else 2, "edges": [
                    {"node": {"name": "Python"}, "size": 60 if first else 40},
                ]},
            }
            user = {
                "repositories": {"nodes": [repo], "pageInfo": {
                    "hasNextPage": first, "endCursor": "next" if first else None,
                }},
                "contributionsCollection": {"contributionYears": [2025, 2024]},
            }
        else:
            year = variables["start"][:4]
            dates = {
                "2024": {"2024-12-30": 3, "2024-12-31": 2, "2025-01-01": 99},
                "2025": {"2024-12-31": 99, "2025-01-01": 4, "2025-01-02": 0},
            }[year]
            days = [{"date": day, "contributionCount": count} for day, count in dates.items()]
            user = {"contributionsCollection": {
                "totalCommitContributions": 2 if year == "2024" else 3,
                "contributionCalendar": {"weeks": [{"contributionDays": days}]},
            }}
        return {"data": {"user": user}}

    monkeypatch.setattr(profile, "github", github)
    stats = profile.fetch_stats("test", datetime(2025, 1, 2, 12, tzinfo=timezone.utc))
    assert stats == profile.Stats(
        commits=5, contributions=9, current_streak=3, longest_streak=3, stars=9,
        public_repos=3, non_fork_repos=2, languages={"Python": 100, "C": 80},
    )


def test_empty_and_expired_streaks():
    today = date(2025, 2, 4)
    assert profile.streaks([], today) == (0, 0)
    assert profile.streaks([date(2025, 2, 1), date(2025, 2, 2)], today) == (0, 2)
    assert profile.streaks([date(2025, 2, 1), today], today) == (1, 1)
