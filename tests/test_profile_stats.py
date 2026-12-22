import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import profile_stats as stats
import build_profile as renderer


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.state = json.loads((ROOT / "profile-stats.json").read_text())
        self.cache = {**self.state["tests"]["Stacktris"], "run_number": 17, "attempt": 1}
        self.sha = "a" * 40

    def job(self, i, n, count=84):
        return {"id": i, "run_id": 44, "run_attempt": 2, "head_sha": self.sha,
                "name": f"test (3.{n})", "conclusion": "success", "steps": [
                    {"name": f"profile-tests/v1 pytest {count}", "status": "completed", "conclusion": "success"}]}

    def count(self, jobs):
        return stats.counts_from_jobs(jobs, stats.SPECS["Stacktris"][1], 44, 2, self.sha)

    def test_matrix_counts_same_passes_once(self):
        self.assertEqual(self.count([self.job(i, i + 10) for i in range(4)]), {"pytest": 84})

    def test_structured_source_can_grow_or_shrink(self):
        self.assertEqual(self.count([self.job(0, 12, 93)]), {"pytest": 93})
        self.assertEqual(self.count([self.job(0, 12, 81)]), {"pytest": 81})

    def test_unequal_replicas_rejected(self):
        with self.assertRaises(ValueError):
            self.count([self.job(1, 11), self.job(2, 12, 83)])

    def test_missing_skipped_wrong_job_or_failed_ignored_or_rejected(self):
        for replace in ({"name": "Unit tests"}, {"steps": []}, {"conclusion": "failure"},
                        {"run_attempt": 1}, {"head_sha": "b" * 40}):
            with self.subTest(replace=replace), self.assertRaises(ValueError):
                self.count([dict(self.job(1, 12), **replace)])
        for val in ("00", "-1", "many", "2 passed"):
            with self.subTest(val=val), self.assertRaises(ValueError):
                self.count([self.job(1, 12, val)])

    def test_one_report_per_suite_per_job(self):
        j = self.job(1, 12)
        j["steps"] *= 2
        with self.assertRaises(ValueError):
            self.count([j])

    def test_source_must_cover_exact_suite_set(self):
        j = self.job(1, 12)
        with self.assertRaises(ValueError):
            stats.counts_from_jobs([j], {"pytest": (j["name"],), "frontend": ("frontend",)}, 44, 2, self.sha)

    def test_latest_successful_workflow_must_be_public_main_push(self):
        meta = {"private":False, "full_name":"ZenzerJs/Stacktris", "default_branch":"main"}
        run = dict(id=44, repository=meta, head_repository=meta, head_branch="main", event="push",
                   status="completed", conclusion="success", workflow_id=410069195, head_sha=self.sha,
                   path=".github/workflows/ci.yml", run_attempt=2, run_number=99, created_at="2026-12-23T10:00:01Z")
        def request(path, **params):
            if path.endswith("Stacktris"):
                return meta
            if path.endswith("/runs"):
                self.assertEqual(params, dict(branch="main",event="push",status="success",per_page=1))
                return {"workflow_runs":[run]}
            self.assertTrue(path.endswith("/runs/44/attempts/2/jobs"), path)
            return {"total_count":1,"jobs":[self.job(7, 12, 87)]}
        result = stats.test_snapshot(request, "Stacktris", self.cache)
        self.assertEqual((result["sha"],result["suites"]), (self.sha,{"pytest":87}))
        for k, v in (("event","pull_request"),("head_branch","gh-pages"),("conclusion","failure"),
                     ("path",".github/workflows/ledger.yml"),("workflow_id",1)):
            old = run[k]; run[k] = v
            with self.subTest(k=k), self.assertRaises(ValueError):
                stats.test_snapshot(request, "Stacktris", self.cache)
            run[k] = old

    def test_ledger_schedule_cannot_refresh_older_ripple_evidence(self):
        cached=self.state["tests"]["Ripple"]
        meta={"private":False,"full_name":"ZenzerJs/Ripple","default_branch":"main"}
        def request(path, **params):
            if path.endswith("/Ripple"):
                return meta
            self.assertIn("408821087", path)
            self.assertEqual(params["event"], "push")
            return {"workflow_runs":[dict(repository=meta,head_repository=meta,head_branch="main",
                event="push",status="completed",conclusion="success",workflow_id=408821087,
                path=".github/workflows/offline.yml",head_sha=cached["sha"],id=cached["run"],
                run_number=cached["run_number"],run_attempt=cached["attempt"])]}
        self.assertEqual(stats.test_snapshot(request,"Ripple",cached),cached)

    def test_partial_search_or_total_outage_preserves_state(self):
        def offline(*a,**kw): raise OSError("offline")
        before=copy.deepcopy(self.state)
        self.assertEqual(stats.refresh(self.state, offline, offline), before)
        self.assertEqual(self.state, before)
        with self.assertRaises(ValueError):
            stats.search(lambda *a,**kw:dict(incomplete_results=True,total_count=0,items=[]),"is:merged")

    def test_commit_search_validates_total_without_pagination(self):
        item = {"sha": self.sha, "author": {"login": "ZenzerJs"}, "repository": {"private": False}}
        def response(n, items):
            def get(path, **kw):
                self.assertEqual(path, "search/commits")
                self.assertEqual(kw, {"q": "is:public author:ZenzerJs", "per_page": 1})
                return {"incomplete_results": False, "total_count": n, "items": items}
            return get
        self.assertEqual(stats.authored_commit_count(response(1234, [item])), 1234)
        self.assertEqual(stats.authored_commit_count(response(0, [])), 0)
        for n, sample in [(3, []), (0, [item]), (False, []), (-1, []),
                          (1, [{**item, "repository": {"private": True}}]),
                          (1, [{**item, "author": {"login": "someone-else"}}])]:
            with self.subTest(n=n, sample=sample), self.assertRaises(ValueError):
                stats.authored_commit_count(response(n, sample))

    def test_partial_commit_result_keeps_last_good_and_unknown_stays_unknown(self):
        def get(path, **kw):
            if path == "search/commits":
                return {"incomplete_results": True, "total_count": 0, "items": []}
            raise OSError("not in fixture")
        def offline(*args, **kw): raise OSError("not in fixture")
        old = copy.deepcopy(self.state)
        old["authored_commits"] = 77
        self.assertEqual(stats.refresh(old, get, offline)["authored_commits"], 77)
        old.pop("authored_commits")
        self.assertNotIn("authored_commits", stats.refresh(old, get, offline))

    def test_authored_issues_are_separate_from_prs(self):
        queries = []
        def get(path, **kw):
            q = kw.get("q", "")
            if path != "search/issues" or "is:issue" not in q:
                raise OSError("not in fixture")
            queries.append(q)
            return dict(items=[], total_count=7 if "is:open" in q else 0, incomplete_results=False)
        def unavailable(*a, **kw): raise OSError("not in fixture")
        older = copy.deepcopy(self.state)
        older.pop("issues", None)
        updated = stats.refresh(older, get, unavailable)
        self.assertEqual(queries, [f"is:public is:issue author:ZenzerJs is:{status}"
                                   for status in ("open", "closed")])
        self.assertEqual(updated["issues"], {"open": 7, "closed": 0})
        self.assertEqual(updated["prs"], older["prs"])
        self.assertNotIn("issues", older)

    def test_incomplete_issue_search_preserves_pair_or_unmeasured(self):
        def get(path, **kw):
            q = kw.get("q", "")
            if path != "search/issues" or "is:issue" not in q:
                raise OSError("not in fixture")
            return dict(items=[], total_count=55, incomplete_results="is:closed" in q)
        def unavailable(*a, **kw): raise OSError("not in fixture")
        known = copy.deepcopy(self.state)
        known["issues"] = {"open": 3, "closed": 4}
        self.assertEqual(stats.refresh(known, get, unavailable)["issues"], known["issues"])
        known.pop("issues")
        self.assertNotIn("issues", stats.refresh(known, get, unavailable))

    def test_external_prs_exclude_forks_sort_by_merge_not_last_update(self):
        def issue(name, num, day):
            return {"repository_url":"https://api.github.com/repos/"+name, "number":num,"user":{"login":"ZenzerJs"},
                    "pull_request":{"merged_at":f"2026-12-{day}T00:00:00Z"}, "title":"Example"}
        items=[issue("Up/Old",2,15),issue("Collab/Fork",1,19),issue("Up/Old",3,17)]
        def get(path,**kw):
            if path=="search/issues": return dict(items=items,total_count=3,incomplete_results=False)
            name=path.removeprefix("repos/")
            return {"fork":name=="Collab/Fork","private":False,"full_name":name}
        actual=stats.external(get)
        self.assertEqual(actual["total"],2)
        self.assertEqual([i["number"] for i in actual["recent"]],[3,2])

    def test_merger_uses_actual_actor_and_complete_collection(self):
        def getter(name, cursor):
            nodes = ([{"number":1,"mergedBy":{"login":"other"}}] if cursor is None else
                     [{"number":2,"mergedBy":{"login":"ZenzerJs"}},{"number":3,"mergedBy":None}])
            return {"isPrivate":False,"nameWithOwner":"ZenzerJs/portfolio","pullRequests":{
                "totalCount":3,"nodes":nodes,"pageInfo":{"hasNextPage":cursor is None,"endCursor":"a"}}}
        self.assertEqual(stats.count_merges_in_repo("portfolio",getter),1)
        def incomplete(name,cursor):
            x=getter(name,cursor)
            x["pullRequests"]["totalCount"]=4
            return x
        with self.assertRaises(ValueError): stats.count_merges_in_repo("portfolio",incomplete)

    def test_render_escapes_and_bounds_dynamic_titles(self):
        theme = json.loads((ROOT / "profile.json").read_text())["themes"]["dark"]
        item = {"title":"<tag> "+ "W"*300, "prNumber":123, "repo":"Org/Repo"}
        for w,narrow in ((210,True),(448,False)):
            svg = renderer.render_oss_pr(item,w,narrow,theme)
            self.assertIn("&lt;tag&gt;",svg)
            self.assertIn("…",svg)
            self.assertNotIn("<tag>",svg)
