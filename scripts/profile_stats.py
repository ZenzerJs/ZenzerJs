"""Public GitHub stats only. A source that cannot be verified keeps its own last good value."""
from __future__ import annotations

import copy
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

OWNER = "ZenzerJs"
RUN_FILES = {"Ripple": "offline.yml"}
# Only named suites from the specified workflow AND jobs count; no matrix multiplier.
SPECS = {
    "ResumeForge": (384997035, {
        "unit": ("Unit & PostgreSQL Integration",),
        "postgres": ("Unit & PostgreSQL Integration",),
        "playwright": ("Build & Resume Render Gate",),
    }),
    "Ai-Lab": (354402793, {s: ("verify-stack",) for s in
                           ("unit", "snapshot", "integration", "dashboard")}),
    "portfolio": (424561366, {"vitest": ("Typecheck, Lint, Test & Build",)}),
    "Stacktris": (410069195, {"pytest": tuple(f"test (3.{v})" for v in (10, 11, 12, 13))}),
    "Ripple": (408821087, {"pytest": ("test",), "frontend": ("frontend",)}),
}
HEADER_REPOS = ("ResumeForge", "Ai-Lab", "portfolio", "Stacktris")
PREFIX = "profile-tests/v1 "
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
SHAS = re.compile(r"[0-9a-f]{40}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(path: str, **params):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ZenzerJs-profile-stats",
               "X-GitHub-Api-Version": "2022-11-28"}
    # All REST resources here are public; never send repository credentials.
    url = "https://api.github.com/" + path + ("?" + urlencode(params) if params else "")
    with build_opener(NoRedirect).open(Request(url, headers=headers), timeout=12) as resp:
        data = resp.read(3_000_001)
    if len(data) > 3_000_000:
        raise ValueError("response too large")
    return json.loads(data)


def require(value, why):
    if not value:
        raise ValueError(why)


def natural(n):
    return type(n) is int and n >= 0


def search(get, qualifiers, *, kind="pr", per_page=1, page=1):
    require(kind in ("pr", "issue"), "invalid search kind")
    result = get("search/issues", q=f"is:public is:{kind} " + qualifiers, per_page=per_page, page=page)
    require(result.get("incomplete_results") is False and natural(result.get("total_count"))
            and isinstance(result.get("items"), list), "incomplete GitHub search")
    return result


def authored_commit_count(get):
    # Use the search total, not the capped number of retrievable results (1,000).
    result = get("search/commits", q=f"is:public author:{OWNER}", per_page=1)
    n = result["total_count"]
    items = result["items"]
    require(result.get("incomplete_results") is False and natural(n)
            and isinstance(items, list) and len(items) == min(n, 1), "incomplete commit search")
    if items:
        first = items[0]
        require(first["repository"]["private"] is False and SHAS.fullmatch(first["sha"])
                and first["author"]["login"].lower() == OWNER.lower(), "unexpected commit sample")
    return n


def external(get):
    q = f"is:merged author:{OWNER} -user:{OWNER}"
    first = search(get, q, per_page=100)
    n = first["total_count"]
    require(n <= 1000, "external search needs date partitioning")
    items = first["items"][:]
    for page in range(2, (n + 99) // 100 + 1):
        result = search(get, q, per_page=100, page=page)
        require(result["total_count"] == n, "search changed during pagination")
        items.extend(result["items"])
    require(len(items) == n, "partial external search")
    repos, seen, upstream = {}, set(), []
    for item in items:
        name = item["repository_url"].removeprefix("https://api.github.com/repos/")
        require(REPO.fullmatch(name) and name.split("/")[0].lower() != OWNER.lower()
                and item["user"]["login"].lower() == OWNER.lower(), "unexpected PR identity")
        if name not in repos:
            repo = get("repos/" + name)
            require(repo["private"] is False and repo["full_name"].lower() == name.lower()
                    and type(repo.get("fork")) is bool, "repository mismatch")
            repos[name] = not repo["fork"]
        number = item["number"]
        require(type(number) is int and number > 0 and (name, number) not in seen,
                "duplicate or invalid PR")
        seen.add((name, number))
        date = item["pull_request"]["merged_at"]
        datetime.strptime(date, "%Y-%m-%dT%H:%M:%SZ")
        require(isinstance(item["title"], str) and item["title"].strip(), "invalid PR title")
        if repos[name]:
            upstream.append({"repo": name, "number": number, "title": item["title"], "merged_at": date})
    upstream.sort(key=lambda x: (x["merged_at"], x["repo"], x["number"]), reverse=True)
    return {"total": len(upstream), "recent": upstream[:3]}


def counts_from_jobs(jobs, expected, run_id, attempt, sha):
    seen, job_ids = {}, set()
    for j in jobs:
        require(j["id"] not in job_ids and j["run_id"] == run_id and j["run_attempt"] == attempt
                and j["head_sha"] == sha, "inconsistent job source")
        job_ids.add(j["id"])
        found = set()
        for step in j.get("steps", []):
            label = step["name"]
            if not label.startswith(PREFIX) or step.get("conclusion") == "skipped":
                continue
            m = re.fullmatch(r"profile-tests/v1 ([a-z][a-z0-9-]*) ([1-9][0-9]{0,6})", label)
            require(m and j.get("conclusion") == "success" and step.get("conclusion") == "success"
                    and step.get("status") == "completed", "invalid or unsuccessful test report")
            suite, value = m[1], int(m[2])
            require(suite in expected and j["name"] in expected[suite] and suite not in found,
                    "unexpected or duplicate test report")
            require(seen.get(suite, value) == value, "matrix replicas disagree")
            seen[suite] = value
            found.add(suite)
    require(set(seen) == set(expected), "one or more evidence steps missing")
    return dict(sorted(seen.items()))


def test_snapshot(get, name, cached):
    repo = OWNER + "/" + name
    base = "repos/" + repo
    wf, expected = SPECS[name]
    meta = get(base)
    require(meta["full_name"].lower() == repo.lower() and meta["private"] is False
            and meta["default_branch"] == "main", "unexpected default branch or repository")
    result = get(f"{base}/actions/workflows/{wf}/runs", branch="main", event="push",
                 status="success", per_page=1)
    runs = result["workflow_runs"]
    require(len(runs) == 1, "no verified default-branch run")
    r = runs[0]
    require(r["head_repository"]["full_name"].lower() == repo.lower() and
            r["repository"]["full_name"].lower() == repo.lower() and
            r["head_branch"] == "main" and r["event"] == "push" and r["status"] == "completed" and
            r["conclusion"] == "success" and r["workflow_id"] == wf and
            r["path"] == ".github/workflows/" + RUN_FILES.get(name, "ci.yml") and
            SHAS.fullmatch(r["head_sha"]), "wrong workflow or revision")
    run_id, attempt, sha = r["id"], r["run_attempt"], r["head_sha"]
    require(all(type(i) is int and i > 0 for i in (run_id, attempt, r["run_number"])), "invalid run")
    if (r["run_number"], attempt) <= (cached["run_number"], cached["attempt"]):
        return cached
    endpoint = f"{base}/actions/runs/{run_id}/attempts/{attempt}/jobs"
    first = get(endpoint, per_page=100, page=1)
    jobs, total = first["jobs"][:], first["total_count"]
    require(natural(total) and 0 < total <= 1000, "unbounded or empty jobs response")
    for page in range(2, (total + 99) // 100 + 1):
        p = get(endpoint, per_page=100, page=page)
        require(p["total_count"] == total, "inconsistent jobs pagination")
        jobs.extend(p["jobs"])
    require(len(jobs) == total, "incomplete jobs response")
    suites = counts_from_jobs(jobs, expected, run_id, attempt, sha)
    date = r["created_at"]
    datetime.strptime(date, "%Y-%m-%dT%H:%M:%SZ")
    return {"sha": sha, "run": run_id, "run_number": r["run_number"], "attempt": attempt,
            "date": date, "suites": suites}


MERGES_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner isPrivate
    pullRequests(states: [MERGED], first: 100, after: $cursor, orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount nodes { number mergedBy { login } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def graphql(name, cursor):
    token = os.environ.get("GITHUB_TOKEN")
    require(token, "GraphQL needs a token; no broader token is required")
    payload = json.dumps({"query": MERGES_QUERY, "variables": {
        "owner": OWNER, "name": name, "cursor": cursor}}).encode()
    req = Request("https://api.github.com/graphql", data=payload, headers={
        "Authorization": "Bearer " + token, "User-Agent": "ZenzerJs-profile-stats",
        "Content-Type": "application/json"})
    with build_opener(NoRedirect).open(req, timeout=12) as resp:
        result = json.loads(resp.read(1_000_001))
    require(not result.get("errors"), "GraphQL returned incomplete data")
    return result["data"]["repository"]


def count_merges_in_repo(name, read):
    seen, cursors = set(), set()
    count = 0
    cursor = expected = None
    for _ in range(100):
        repo = read(name, cursor)
        require(repo["isPrivate"] is False and repo["nameWithOwner"].lower() == (OWNER + "/" + name).lower(),
                "wrong or nonpublic repository")
        pr = repo["pullRequests"]
        total = pr["totalCount"]
        require(natural(total) and (expected is None or expected == total), "scope changed during pagination")
        expected = total
        for item in pr["nodes"]:
            number = item["number"]
            require(type(number) is int and number > 0 and number not in seen, "invalid or duplicate pull request")
            seen.add(number)
            count += (item["mergedBy"] or {}).get("login", "").lower() == OWNER.lower()
        info = pr["pageInfo"]
        if info["hasNextPage"] is False:
            require(len(seen) == expected, "incomplete merged PR collection")
            return count
        cursor = info["endCursor"]
        require(info["hasNextPage"] is True and cursor and cursor not in cursors, "invalid pagination")
        cursors.add(cursor)
    raise ValueError("merged PR collection larger than configured bounds")


SECTIONS = ("all", "commits", "prs", "issues", "tests")


def refresh(previous, get=api, read_graph=graphql, *, section="all"):
    require(section in SECTIONS, "unknown stats section")
    state = copy.deepcopy(previous)

    def update(target, key, fn):
        try:
            target[key] = fn()
        except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
            print(f"[warn] {key}: keeping last verified value ({exc})", file=sys.stderr)

    if section in ("all", "commits"):
        update(state, "authored_commits", lambda: authored_commit_count(get))
    if section in ("all", "prs"):
        for key, q in {"authored_merged": f"author:{OWNER} is:merged",
                       "authored_open": f"author:{OWNER} is:open"}.items():
            update(state["prs"], key, lambda: search(get, q)["total_count"])
        update(state["prs"], "external", lambda: external(get))
        update(state["prs"], "merged_by_tracked",
               lambda: sum(count_merges_in_repo(n, read_graph) for n in SPECS))
    if section in ("all", "issues"):
        # Keep the issue pair together; a partial search cannot overwrite a good pair.
        update(state, "issues", lambda: {
            status: search(get, f"author:{OWNER} is:{status}", kind="issue")["total_count"]
            for status in ("open", "closed")
        })
    if section in ("all", "tests"):
        for name in SPECS:
            update(state["tests"], name, lambda: test_snapshot(get, name, state["tests"][name]))
    return state


def counts(state):
    return {name: sum(record["suites"].values()) for name, record in state["tests"].items()}


def read_state(path: Path, offline: bool, section="all"):
    state = json.loads(path.read_text())
    return state if offline else refresh(state, section=section)
