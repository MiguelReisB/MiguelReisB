#!/usr/bin/env python3
"""Builds assets/terminal-stats.svg from the GitHub GraphQL API.

Private repositories only contribute to totals and percentages.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

LOGIN = os.environ.get("GITHUB_LOGIN", "MiguelReisB")
OUTPUT = Path("assets/terminal-stats.svg")
IGNORED_LANGUAGES = {"Jupyter Notebook"}  # notebook file sizes skew the chart

REPOS_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    id
    pullRequests { totalCount }
    issues(states: OPEN) { totalCount }
    repositories(first: 50, after: $cursor,
                 affiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER],
                 ownerAffiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER]) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name isPrivate isFork isArchived stargazerCount
        owner { login }
        languages(first: 20) { edges { size node { name color } } }
      }
    }
  }
}"""

BRANCHES_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/heads/", first: 100, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes { name }
    }
  }
}"""

HISTORY_QUERY = """
query($owner: String!, $name: String!, $ref: String!, $id: ID!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    ref(qualifiedName: $ref) {
      target {
        ... on Commit {
          history(first: 100, after: $cursor, author: {id: $id}) {
            pageInfo { hasNextPage endCursor }
            nodes { oid abbreviatedOid messageHeadline committedDate }
          }
        }
      }
    }
  }
}"""


def graphql(query, **variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {os.environ['STATS_TOKEN']}"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.load(resp)
    if body.get("errors"):
        # Error type only: Actions logs are public.
        types = {e.get("type", "ERROR") for e in body["errors"]}
        sys.exit(f"GitHub API error: {', '.join(types)}")
    return body["data"]


def paginate(query, path, **variables):
    cursor = None
    while True:
        node = graphql(query, cursor=cursor, **variables)
        for key in path:
            node = node[key]
        yield from node["nodes"]
        if not node["pageInfo"]["hasNextPage"]:
            return
        cursor = node["pageInfo"]["endCursor"]


def collect():
    user = graphql(REPOS_QUERY, login=LOGIN, cursor=None)["user"]
    repos = list(paginate(REPOS_QUERY, ["user", "repositories"], login=LOGIN))

    commits = {}  # oid -> data; the dict avoids counting a commit twice across branches
    for repo in repos:
        target = {"owner": repo["owner"]["login"], "name": repo["name"]}
        public = not repo["isPrivate"] and repo["name"].lower() != LOGIN.lower()
        for branch in paginate(BRANCHES_QUERY, ["repository", "refs"], **target):
            history = paginate(
                HISTORY_QUERY, ["repository", "ref", "target", "history"],
                ref=f"refs/heads/{branch['name']}", id=user["id"], **target,
            )
            for c in history:
                if c["oid"] not in commits or public:
                    commits[c["oid"]] = {**c, "repo": repo["name"], "public": public}

    owned = [r for r in repos
             if r["owner"]["login"].lower() == LOGIN.lower() and not r["isFork"]]
    languages_by_size = {}
    for repo in owned:
        for e in repo["languages"]["edges"]:
            name = e["node"]["name"]
            if name not in IGNORED_LANGUAGES:
                total, color = languages_by_size.get(name, (0, e["node"]["color"]))
                languages_by_size[name] = (total + e["size"], color)

    total_size = sum(t for t, _ in languages_by_size.values()) or 1
    top = sorted(languages_by_size.items(), key=lambda i: i[1][0], reverse=True)[:6]
    public_commits = sorted((c for c in commits.values() if c["public"]),
                            key=lambda c: c["committedDate"], reverse=True)

    return {
        "totals": [
            ("commits", len(commits)),
            ("repositories", sum(not r["isArchived"] for r in owned)),
            ("pull_requests", user["pullRequests"]["totalCount"]),
            ("open_issues", user["issues"]["totalCount"]),
            ("stars", sum(r["stargazerCount"] for r in owned)),
        ],
        "languages": [(n, t / total_size * 100, color or "#8b949e") for n, (t, color) in top],
        "log": [(c["abbreviatedOid"], c["repo"], c["messageHeadline"]) for c in public_commits[:3]],
    }


def truncate(text, limit):
    text = "".join(ch for ch in text if ch.isprintable())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(data, now):
    lines = []
    y = 66

    def line(*segments):
        """Each segment is (x, text, css class, extra attributes)."""
        nonlocal y
        delay = len(lines) * 0.15
        texts = "".join(
            f'<text x="{x}" y="{y}" class="{css}" {extra}>{escape(str(t))}</text>'
            for x, t, css, extra in segments
        )
        lines.append(f'<g class="l" style="animation-delay:{delay:.2f}s">{texts}</g>')
        y += 22

    def command(text):
        line((24, "miguel@github", "green", ""), (141, ":~$", "gray", ""),
          (176, text, "white", ""))

    command("./stats.py --all-branches")
    for name, value in data["totals"]:
        line((24, f"{name} ".ljust(22, "."), "gray", ""), (230, value, "cyan", ""))

    y += 10
    command("./languages.sh --top 6")
    langs = data["languages"]
    rest = 100 - sum(pct for _, pct, _ in langs)
    if rest >= 0.05:
        langs = langs + [("Other", rest, "#6e7681")]

    x, bar = 24, ""
    for _, pct, color in langs:
        width = pct / 100 * 802
        bar += f'<rect x="{x:.2f}" y="{y - 13}" width="{width:.2f}" height="16" fill="{color}"/>'
        x += width
    lines.append(f'<g class="l" style="animation-delay:{len(lines) * 0.15:.2f}s">{bar}</g>')
    y += 28

    for i in range(0, len(langs), 4):  # legend: 4 per row
        segments = []
        for col, (name, pct, color) in enumerate(langs[i:i + 4]):
            left = 24 + col * 205
            segments.append((left, "■", "", f'fill="{color}"'))
            segments.append((left + 18, f"{truncate(name, 12)} {pct:.1f}%", "white", ""))
        line(*segments)

    y += 10
    command("git log --oneline -3")
    for sha, repo, msg in data["log"]:
        line((24, sha, "yellow", ""),
              (100, truncate(f"({repo}) {msg}", 82), "white", ""))

    y += 10
    line((24, f"# updated by GitHub Actions on {now:%b %d, %Y %H:%M} (BRT)", "gray", ""))
    command("")
    cursor = f'<rect class="cursor" x="176" y="{y - 35}" width="9" height="16"/>'
    height = y

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="850" height="{height}" viewBox="0 0 850 {height}">
<style>
text {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "DejaVu Sans Mono", monospace; font-size: 14px; white-space: pre; }}
.green {{ fill: #3fb950; }} .white {{ fill: #e6edf3; }} .gray {{ fill: #8b949e; }}
.cyan {{ fill: #56d4dd; font-weight: bold; }} .yellow {{ fill: #d29922; }} .empty {{ fill: #21262d; }}
.l {{ opacity: 0; animation: appear .1s forwards; }}
.cursor {{ fill: #3fb950; animation: blink 1s steps(1) infinite; }}
@keyframes appear {{ to {{ opacity: 1; }} }}
@keyframes blink {{ 50% {{ opacity: 0; }} }}
</style>
<rect x=".5" y=".5" width="849" height="{height - 1}" rx="10" fill="#0d1117" stroke="#30363d"/>
<line x1="0" y1="36" x2="850" y2="36" stroke="#30363d"/>
<circle cx="22" cy="18" r="6" fill="#ff5f56"/><circle cx="42" cy="18" r="6" fill="#ffbd2e"/><circle cx="62" cy="18" r="6" fill="#27c93f"/>
<text x="425" y="23" text-anchor="middle" class="gray">{escape(LOGIN)} — bash</text>
{chr(10).join(lines)}
{cursor}
</svg>
"""


if __name__ == "__main__":
    if not os.environ.get("STATS_TOKEN"):
        sys.exit("Set the STATS_TOKEN secret.")
    svg = render(collect(), datetime.now(ZoneInfo("America/Sao_Paulo")))
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(svg, encoding="utf-8")
