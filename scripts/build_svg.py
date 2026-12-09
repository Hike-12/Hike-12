"""Build the profile card with GITHUB_TOKEN, or replay its saved data offline."""

import argparse
import json
import os
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

LOGIN = "Hike-12"
OUTPUT = Path(__file__).resolve().parents[1] / "assets" / "neofetch.svg"
SVG_NS = "http://www.w3.org/2000/svg"

REPOSITORIES = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    contributionsCollection { contributionYears }
    repositories(first: 100, after: $cursor, ownerAffiliations: [OWNER],
                 privacy: PUBLIC, isFork: false) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner
        stargazerCount
        languages(first: 100) {
          totalCount
          edges { size node { name } }
        }
      }
    }
  }
}
"""

CALENDAR = """
query($login: String!, $start: DateTime!, $end: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $start, to: $end) {
      totalCommitContributions
      contributionCalendar { weeks { contributionDays { date contributionCount } } }
    }
  }
}
"""


@dataclass
class Stats:
    commits: int
    contributions: int
    current_streak: int
    longest_streak: int
    stars: int
    public_repos: int
    non_fork_repos: int
    languages: dict[str, int]


def github(token, path, body=None):
    request = Request(
        "https://api.github.com" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "Hike-12-profile",
        },
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def query_user(token, query, **variables):
    result = github(token, "/graphql", {
        "query": query, "variables": {"login": LOGIN, **variables},
    })
    if result.get("errors"):
        raise RuntimeError(", ".join(error["message"] for error in result["errors"]))
    return result["data"]["user"]


def streaks(active_days, today):
    """An open UTC day gives the streak through yesterday time to continue."""
    one_day = timedelta(days=1)
    previous = None
    run = longest = 0
    for day in sorted(active_days):
        run = run + 1 if previous == day - one_day else 1
        longest = max(run, longest)
        previous = day
    current = run if previous in (today, today - one_day) else 0
    return current, longest


def fetch_stats(token, now):
    public_repos = github(token, f"/users/{LOGIN}")["public_repos"]
    stars = non_fork_repos = 0
    languages = Counter()
    cursor = None
    while True:
        user = query_user(token, REPOSITORIES, cursor=cursor)
        repos = user["repositories"]
        for repo in repos["nodes"]:
            non_fork_repos += 1
            stars += repo["stargazerCount"]
            breakdown = repo["languages"]
            if breakdown["totalCount"] > len(breakdown["edges"]):
                # REST returns the full byte breakdown when one GraphQL page cannot.
                languages.update(github(token, f"/repos/{repo['nameWithOwner']}/languages"))
            else:
                for edge in breakdown["edges"]:
                    languages[edge["node"]["name"]] += edge["size"]
        if not repos["pageInfo"]["hasNextPage"]:
            break
        cursor = repos["pageInfo"]["endCursor"]

    days = {}
    commits = 0
    for year in user["contributionsCollection"]["contributionYears"]:
        start = date(year, 1, 1)
        end = min(now, datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
        collection = query_user(
            token, CALENDAR, start=f"{start}T00:00:00Z", end=end.isoformat(),
        )["contributionsCollection"]
        commits += collection["totalCommitContributions"]
        for week in collection["contributionCalendar"]["weeks"]:
            for day in week["contributionDays"]:
                when = date.fromisoformat(day["date"])
                if start <= when <= end.date() and day["contributionCount"]:
                    days[when] = day["contributionCount"]

    current, longest = streaks(days, now.date())
    return Stats(commits, sum(days.values()), current, longest, stars,
                 public_repos, non_fork_repos, dict(languages))


def render(stats):
    width, height = 680, 338
    accent, ink, muted = "#38bdf8", "#e6edf3", "#8b949e"
    border = "#30363d"
    key_x, value_x, right = 188, 285, width - 24
    svg = ET.Element("svg", {
        "xmlns": SVG_NS, "width": str(width), "height": str(height),
        "viewBox": f"0 0 {width} {height}", "role": "img",
        "aria-labelledby": "title description",
        "font-family": "ui-monospace, SFMono-Regular, Consolas, Liberation Mono, monospace",
    })
    ET.SubElement(svg, "title", id="title").text = "aliqyaan@github"
    ET.SubElement(svg, "desc", id="description").text = (
        "All available years of GitHub contributions. The current streak can continue "
        "from yesterday in UTC. Stars and language bytes cover owned public non-fork repositories."
    )
    ET.SubElement(svg, "metadata").text = json.dumps(asdict(stats), sort_keys=True)

    def rect(x, y, w, h, color, parent=svg, **attrs):
        return ET.SubElement(parent, "rect", {
            "x": str(x), "y": str(y), "width": str(w), "height": str(h), "fill": color, **attrs,
        })

    def text(x, y, value, size=16, color=ink, room=None):
        # An explicit advance keeps columns aligned across monospace font fallbacks.
        advance = min(len(value) * size * 0.60, room if room is not None else right - x)
        label = ET.SubElement(svg, "text", {
            "x": str(x), "y": str(y), "font-size": str(size), "fill": color,
            "textLength": f"{advance:.1f}", "lengthAdjust": "spacingAndGlyphs",
        })
        label.text = value
        return label

    rect(0.5, 0.5, width - 1, height - 1, "#0d1117", rx="10", stroke=border)
    rect(1, 37, width - 2, 1, border)
    for x in (18, 30, 42):
        rect(x, 16, 6, 6, "#505a65", rx="3")
    text(65, 24, "$ neofetch", 14, muted)

    # Three cut polygons form the H12 terminal mark.
    emblem = ET.SubElement(svg, "g", fill=accent, **{"aria-hidden": "true"})
    for points in (
        "28,158 37,158 37,179 57,179 57,158 66,158 66,209 57,209 57,188 37,188 37,209 28,209",
        "75,169 88,158 97,158 97,209 88,209 88,170 75,181",
        "107,168 117,158 138,158 146,166 146,180 116,201 146,201 146,209 106,209 106,197 137,175 137,167 121,167 113,175",
    ):
        ET.SubElement(emblem, "polygon", points=points)
    rect(166, 60, 1, 256, border)

    text(key_x, 76, "aliqyaan@github", 22, accent).set("font-weight", "600")
    rows = (
        ("Focus", "Full-stack & Python tooling"),
        ("Stack", "Python · TypeScript · React"),
        ("Commits", f"{stats.commits:,} · {stats.contributions:,} total contributions"),
        ("Streak", f"{stats.current_streak:,}d current · {stats.longest_streak:,}d longest"),
        ("Stars", f"{stats.stars:,}"),
        ("Repos", f"{stats.public_repos:,} public · {stats.non_fork_repos:,} non-fork"),
    )
    for index, (key, value) in enumerate(rows):
        y = 108 + 24 * index
        text(key_x, y, key, color=muted)
        text(value_x, y, value)

    text(key_x, 259, "Languages", color=muted)
    bar_width = right - value_x
    bar = ET.SubElement(svg, "g", id="language-bar")
    rect(value_x, 251, bar_width, 8, border, parent=bar)
    ranked = sorted(stats.languages.items(), key=lambda item: (-item[1], item[0]))
    total = sum(size for _, size in ranked)
    if total:
        segments = ranked[:3]
        if len(ranked) > 3:
            segments.append(("Other", sum(size for _, size in ranked[3:])))
        colors = (accent, "#84afc9", "#bbc7d1", "#536273")
        used = edge = 0
        for index, (name, size) in enumerate(segments):
            used += size
            next_edge = round(bar_width * used / total)
            rect(value_x + edge, 251, next_edge - edge, 8, colors[index], parent=bar)
            edge = next_edge

            x = value_x + (index % 2) * (bar_width // 2)
            y = 284 + (index // 2) * 21
            rect(x, y - 8, 7, 7, colors[index])
            share = f"{size / total:.1%}"
            if share == "0.0%" and size:
                share = "<0.1%"
            name = "".join(ch if ch.isprintable() else "�" for ch in name)
            short_name = name if len(name) <= 17 else name[:16] + "…"
            label = text(x + 14, y, f"{short_name} {share}", 13, room=bar_width // 2 - 24)
            ET.SubElement(label, "title").text = f"{name} ({size:,} bytes)"
    else:
        text(value_x, 284, "No language data", 13, muted)

    ET.indent(svg, space="  ")
    return ET.tostring(svg, encoding="utf-8") + b"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="rebuild from the last saved card")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN")
    if token and not args.offline:
        stats = fetch_stats(token, datetime.now(timezone.utc))
        source = "GitHub"
    else:
        if not args.offline and os.environ.get("GITHUB_ACTIONS") == "true":
            parser.exit(1, "GITHUB_TOKEN is required for an Actions refresh.\n")
        if not OUTPUT.exists():
            parser.exit(1, "Set GITHUB_TOKEN to build the first card.\n")
        snapshot = ET.parse(OUTPUT).findtext(f"{{{SVG_NS}}}metadata")
        stats = Stats(**json.loads(snapshot))
        source = "saved GitHub snapshot"

    card = render(stats)
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_bytes(card)
    print(f"Built {OUTPUT.name} from {source}.")


if __name__ == "__main__":
    main()
