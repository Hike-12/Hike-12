"""Build both profile SVGs from GitHub, or replay their saved data offline."""

import argparse
import json
import math
import os
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

LOGIN = "Hike-12"
OUTPUT = Path(__file__).resolve().parents[1] / "assets" / "neofetch.svg"
SKYLINE_OUTPUT = OUTPUT.with_name("skyline.svg")
SVG_NS = "http://www.w3.org/2000/svg"
WIDTH = 850
WEEKS = 52
BORDER = "#1e293b"
INK = "#dbeafe"
BLUE = "#3b82f6"
HIGHLIGHT = "#60a5fa"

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


@dataclass
class Skyline:
    first_day: str
    contributions: list[int]
    commits: list[int]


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


def fetch_skyline(token, today):
    # GitHub weeks start on Sunday. Exclude the partial week and its future days.
    this_sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    start = this_sunday - timedelta(weeks=WEEKS)
    end = this_sunday - timedelta(days=1)
    collection = query_user(
        token, CALENDAR, start=f"{start}T00:00:00Z", end=f"{end}T23:59:59Z",
    )["contributionsCollection"]
    calendar = {
        day["date"]: day["contributionCount"]
        for week in collection["contributionCalendar"]["weeks"]
        for day in week["contributionDays"]
    }
    dates = [(start + timedelta(days=i)).isoformat() for i in range(WEEKS * 7)]
    contributions = [calendar[day] for day in dates]

    # Calendar counts include issues, reviews and PRs. Batch the commit-only
    # daily totals separately, without a per-repository result limit.
    commits = []
    for offset in range(0, len(dates), 28):
        batch = dates[offset:offset + 28]
        fields = "\n".join(
            f'd{i}: contributionsCollection(from: "{day}T00:00:00Z", '
            f'to: "{day}T23:59:59Z") {{ totalCommitContributions }}'
            for i, day in enumerate(batch)
        )
        user = query_user(token, "query($login: String!) { user(login: $login) {\n" + fields + "\n} }")
        commits.extend(user[f"d{i}"]["totalCommitContributions"] for i in range(len(batch)))
    if sum(commits) != collection["totalCommitContributions"]:
        raise ValueError("Daily commit totals disagree with GitHub's total for the skyline window.")
    return Skyline(start.isoformat(), contributions, commits)


def rect(parent, x, y, width, height, color, **attrs):
    return ET.SubElement(parent, "rect", {
        "x": str(x), "y": str(y), "width": str(width), "height": str(height), "fill": color, **attrs,
    })


def text(svg, x, y, value, size=15, color=INK, room=None, **attrs):
    # An explicit advance keeps columns aligned across monospace font fallbacks.
    advance = len(value) * size * 0.60
    if room is not None:
        advance = min(advance, room)
    label = ET.SubElement(svg, "text", {
        "x": str(x), "y": str(y), "font-size": str(size), "fill": color,
        "textLength": f"{advance:.1f}", "lengthAdjust": "spacingAndGlyphs", **attrs,
    })
    label.text = value
    return label


def canvas(height, title, description, snapshot):
    svg = ET.Element("svg", {
        "xmlns": SVG_NS, "width": "100%", "viewBox": f"0 0 {WIDTH} {height}", "role": "img",
        "aria-labelledby": "title description",
        "font-family": "ui-monospace, SFMono-Regular, Consolas, Liberation Mono, monospace",
    })
    ET.SubElement(svg, "title", id="title").text = title
    ET.SubElement(svg, "desc", id="description").text = description
    ET.SubElement(svg, "metadata").text = json.dumps(asdict(snapshot), sort_keys=True)
    rect(svg, 0.5, 0.5, WIDTH - 1, height - 1, "#0d1117", rx="10", stroke=BORDER)
    return svg


def serialize(svg):
    ET.indent(svg, space="  ")
    return ET.tostring(svg, encoding="utf-8") + b"\n"


def render(stats):
    key_x, value_x, right = 235, 342, WIDTH - 24
    svg = canvas(280, "aliqyaan@github",
                 "All available years of GitHub contributions. The current streak can continue "
                 "from yesterday in UTC. Stars and language bytes cover owned public non-fork repositories.",
                 stats)
    ET.SubElement(svg, "style").text = """
    @keyframes breathe {
      0%, 100% { transform: translateY(2px) scale(.93); opacity: .72 }
      50% { transform: translateY(-3px) scale(1.08); opacity: 1 }
    }
    @keyframes blink { 50% { opacity: 0 } }
    .core { transform-box: fill-box; transform-origin: center; animation: breathe 4.8s ease-in-out infinite }
    .cursor { animation: blink 1.2s step-end infinite }
    @media (prefers-reduced-motion: reduce) { .core, .cursor { animation: none } }
    """
    rect(svg, 1, 35, WIDTH - 2, 1, BORDER)
    for x, color in zip((19, 32, 45), ("#172554", "#1e40af", BLUE)):
        rect(svg, x, 15, 7, 7, color, rx="3.5")
    text(svg, 68, 23, "$ neofetch", 13, HIGHLIGHT)
    rect(svg, 150, 12, 7, 13, BLUE, **{"class": "cursor"})

    emblem = ET.SubElement(svg, "g", transform="translate(110 155)", **{
        "aria-hidden": "true", "stroke-linejoin": "round", "stroke-width": "1.6",
    })
    for outline, fill in (
        ("M0,-68 59,-34 0,0 -59,-34Z", "#172554"),
        ("M-59,-34 0,0 V68 L-59,34Z", "#111d36"),
        ("M0,0 59,-34 V34 L0,68Z", "#10182a"),
    ):
        ET.SubElement(emblem, "path", d=outline, fill=fill, stroke="#2563eb")
    ET.SubElement(emblem, "path", d="M0,-68 V0 M-59,34 0,0 59,34", fill="none",
                  stroke="#1e40af", **{"stroke-dasharray": "2 5"})
    core = ET.SubElement(emblem, "g", {"class": "core"})
    ET.SubElement(core, "path", d="M0,-34 29,-17 V17 L0,34 -29,17 V-17Z",
                  fill="#172554", stroke=BLUE)
    ET.SubElement(core, "path", d="M-29,-17 0,0 29,-17 M0,0 V34", fill="none", stroke=HIGHLIGHT)
    for x, y in ((0, -68), (-59, -34), (59, -34), (0, 68)):
        ET.SubElement(emblem, "circle", cx=str(x), cy=str(y), r="2.3", fill=HIGHLIGHT)
    rect(svg, 207, 57, 1, 201, BORDER)

    text(svg, key_x, 70, "aliqyaan@github", 22, HIGHLIGHT).set("font-weight", "600")
    rows = (
        ("Focus", "Full-stack & Python tooling"),
        ("Stack", "Python · TypeScript · React"),
        ("Commits", f"{stats.commits:,} · {stats.contributions:,} total contributions"),
        ("Streak", f"{stats.current_streak:,}d current · {stats.longest_streak:,}d longest"),
        ("Stars", f"{stats.stars:,}"),
        ("Repos", f"{stats.public_repos:,} public · {stats.non_fork_repos:,} non-fork"),
    )
    for index, (key, value) in enumerate(rows):
        y = 96 + 21 * index
        text(svg, key_x, y, key, color=BLUE)
        text(svg, value_x, y, value, room=right - value_x)

    text(svg, key_x, 229, "Languages", color=BLUE)
    bar_width = right - value_x
    bar = ET.SubElement(svg, "g", id="language-bar")
    rect(bar, value_x, 220, bar_width, 8, BORDER)
    ranked = sorted(stats.languages.items(), key=lambda item: (-item[1], item[0]))
    total = sum(size for _, size in ranked)
    if total:
        segments = ranked[:3]
        if len(ranked) > 3:
            segments.append(("Other", sum(size for _, size in ranked[3:])))
        colors = ("#1d4ed8", BLUE, HIGHLIGHT, "#475569")
        used = edge = 0
        for index, (name, size) in enumerate(segments):
            used += size
            next_edge = round(bar_width * used / total)
            rect(bar, value_x + edge, 220, next_edge - edge, 8, colors[index])
            edge = next_edge

            column = (right - key_x) // 4
            x = key_x + index * column
            rect(svg, x, 248, 7, 7, colors[index], rx="1")
            share = f"{size / total:.1%}"
            if share == "0.0%" and size:
                share = "<0.1%"
            name = "".join(ch if ch.isprintable() else "�" for ch in name)
            short_name = name if len(name) <= 17 else name[:16] + "…"
            label = text(svg, x + 13, 256, f"{short_name} {share}", 12, room=column - 22)
            ET.SubElement(label, "title").text = f"{name} ({size:,} bytes)"
    else:
        text(svg, key_x, 256, "No language data", 12, HIGHLIGHT)

    return serialize(svg)


def render_skyline(skyline):
    start = date.fromisoformat(skyline.first_day)
    peak = max(skyline.commits)
    svg = canvas(320, "Hike-12 commit skyline",
                 f"{WEEKS} complete weeks from {start} through {start + timedelta(weeks=WEEKS, days=-1)}. "
                 f"Each tower represents one GitHub calendar day. Height follows its commit count "
                 f"on a logarithmic scale. The peak is {peak:,} commits in one day.", skyline)
    ET.SubElement(svg, "style").text = """
    @keyframes sweep {
      0%, 24%, 100% { opacity: .94; filter: brightness(1) }
      12% { opacity: 1; filter: brightness(1.65) }
    }
    .wave { animation: sweep 6s ease-in-out infinite }
    @media (prefers-reduced-motion: reduce) { .wave { animation: none } }
    """
    # Stagger the streets to fit the wide calendar. Each square roof retains
    # its two 30-degree isometric edges, independent of the street direction.
    week_x, week_y = 14.3, 2.15
    day_x, day_y = -8.5, 6
    half_width = 8.1
    half_depth = half_width / math.sqrt(3)
    scale = math.log1p(peak) or 1
    strengths = [math.log1p(n) / scale for n in skyline.commits]
    heights = [1.5 + 118 * strength for strength in strengths]
    high = min(i // 7 * week_y + i % 7 * day_y - h for i, h in enumerate(heights))
    low = WEEKS * week_y + 7 * day_y
    origin_x = (WIDTH - WEEKS * week_x - 7 * day_x) / 2
    origin_y = (16 + 262 - high - low) / 2

    def project(week, day):
        return (origin_x + week * week_x + day * day_x,
                origin_y + week * week_y + day * day_y)

    def points(*vertices):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in vertices)

    ground = points(project(0, 0), project(WEEKS, 0), project(WEEKS, 7), project(0, 7))
    ET.SubElement(svg, "polygon", points=ground, fill="#101827", stroke=BORDER)
    # Each palette is roof, sunlit wall, shadow wall.
    palettes = (
        ("#172554", "#15203b", "#101a2d"),
        ("#1e40af", "#192f72", "#172554"),
        ("#2556c8", "#1e40af", "#192e68"),
        ("#2563eb", "#204bb7", "#1b367e"),
        (BLUE, "#2563eb", "#1e40af"),
    )
    city = ET.SubElement(svg, "g", id="city")
    diagonals = WEEKS + 7 - 1
    for depth in range(diagonals):
        delay = -6 + 6 * depth / diagonals
        band = ET.SubElement(city, "g", {"class": "wave", "style": f"animation-delay:{delay:.3f}s"})
        # Both horizontal axes approach the viewer. Paint their shared diagonal together.
        for day in range(max(0, depth - WEEKS + 1), min(6, depth) + 1):
            week = depth - day
            i = week * 7 + day
            count = skyline.commits[i]
            tower = ET.SubElement(band, "g")
            ET.SubElement(tower, "title").text = (
                f"{start + timedelta(days=i)} · Commits {count:,} · Contributions {skyline.contributions[i]:,}"
            )
            x, ground_y = project(week + .5, day + .5)
            y = ground_y - heights[i]
            back, front = (x, y - half_depth), (x, y + half_depth)
            left, right = (x - half_width, y), (x + half_width, y)
            base_left, base_right = (left[0], ground_y), (right[0], ground_y)
            base_front = (x, ground_y + half_depth)
            level = min(4, 1 + int(4 * strengths[i])) if count else 0
            roof, sun, shadow = palettes[level]
            ET.SubElement(tower, "polygon", points=points(left, front, base_front, base_left), fill=sun)
            ET.SubElement(tower, "polygon", points=points(front, right, base_right, base_front), fill=shadow)
            ET.SubElement(tower, "polygon", points=points(back, right, front, left), fill=roof)
            if count and count == peak:
                ET.SubElement(tower, "polyline", points=points(left, back, right), fill="none",
                              stroke=HIGHLIGHT, **{"stroke-width": "1.2", "stroke-linejoin": "round"})

    rect(svg, 1, 278, WIDTH - 2, 1, BORDER)
    text(svg, 24, 303, f"{WEEKS} WEEKS · 3D COMMIT SKYLINE", 12, HIGHLIGHT)
    text(svg, WIDTH - 24, 303, f"PEAK: {peak:,} COMMITS/DAY", 12, HIGHLIGHT, **{"text-anchor": "end"})
    return serialize(svg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="rebuild both SVGs from their saved data")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN")
    if token and not args.offline:
        now = datetime.now(timezone.utc)
        stats = fetch_stats(token, now)
        skyline = fetch_skyline(token, now.date())
        source = "GitHub"
    else:
        if not args.offline and os.environ.get("GITHUB_ACTIONS") == "true":
            parser.exit(1, "GITHUB_TOKEN is required for an Actions refresh.\n")
        if not (OUTPUT.exists() and SKYLINE_OUTPUT.exists()):
            parser.exit(1, "Set GITHUB_TOKEN to build the initial profile SVGs.\n")
        stats = Stats(**json.loads(ET.parse(OUTPUT).findtext(f"{{{SVG_NS}}}metadata")))
        skyline = Skyline(**json.loads(ET.parse(SKYLINE_OUTPUT).findtext(f"{{{SVG_NS}}}metadata")))
        source = "saved GitHub snapshot"

    card = render(stats)
    city = render_skyline(skyline)
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_bytes(card)
    SKYLINE_OUTPUT.write_bytes(city)
    print(f"Built {OUTPUT.name} and {SKYLINE_OUTPUT.name} from {source}.")


if __name__ == "__main__":
    main()
