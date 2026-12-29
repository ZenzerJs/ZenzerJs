import copy
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_profile as renderer
import profile_stats as stats


class SelectedSections(unittest.TestCase):
    def setUp(self):
        self.snapshot = json.loads((ROOT / "profile-stats.json").read_text())

    def test_portfolio_is_first_and_projects_precede_upstream(self):
        profile = json.loads((ROOT / "profile.json").read_text())
        with patch.object(renderer, "README_PATH") as readme:
            renderer.build(offline=True)
            generated = readme.write_text.call_args.args[0]
        portfolio = profile["portfolio"]
        self.assertIn(f'<a href="{portfolio["url"]}"', generated.splitlines()[0])
        self.assertLess(generated.index("nav-portfolio"), generated.index("projects-heading"))
        self.assertNotIn("public/winter/share.jpg", generated)
        # Only the header and three small, independently clickable navigation slices precede projects.
        self.assertEqual(generated[:generated.index("projects-heading")].count("<img "), 4)
        self.assertNotIn('<p align="center">', generated)
        lines = generated.splitlines()
        for key, field, _, _ in renderer.PORTFOLIO_NAV:
            self.assertIn(f'<a href="{portfolio[field]}"', next(line for line in lines if f"nav-{key}." in line))
        for item in profile["projects"]["items"]:
            card = next(line for line in lines if f"{item['id']}-code." in line)
            targets = {item["url"], item["sourceUrl"]}
            self.assertEqual(set(re.findall(r'<a href="([^"]+)"', card)), targets)
            self.assertEqual(card.count("<a "), len(targets))
        self.assertLess(generated.index("projects-heading"), generated.index("oss-heading"))
        self.assertIn(portfolio["resumeUrl"], generated)
        self.assertIn(portfolio["workUrl"], generated)

    def test_only_selected_section_can_access_network_or_change(self):
        for section in ("commits", "prs", "issues", "tests"):
            calls = []
            def request(path, **params):
                calls.append((path, params))
                if section == "commits":
                    self.assertEqual(path, "search/commits")
                    return {"total_count": 0, "items": [], "incomplete_results": False}
                if section in ("issues", "prs"):
                    self.assertEqual(path, "search/issues")
                    self.assertIn("is:" + ("issue" if section == "issues" else "pr"), params["q"])
                    return {"total_count": 0, "items": [], "incomplete_results": False}
                self.assertIn(path, ["repos/" + stats.OWNER + "/" + name for name in stats.SPECS])
                raise OSError("missing suite")
            def graph(*args):
                self.assertEqual(section, "prs")
                raise OSError("unavailable")
            with self.subTest(section=section):
                before = copy.deepcopy(self.snapshot)
                after = stats.refresh(self.snapshot, request, graph, section=section)
                field = "authored_commits" if section == "commits" else section
                self.assertEqual({k:v for k,v in before.items() if k != field},
                                 {k:v for k,v in after.items() if k != field})
                self.assertEqual(self.snapshot, before)
                self.assertTrue(calls)

    def test_unknown_section_does_not_access_network(self):
        with self.assertRaises(ValueError):
            stats.refresh(self.snapshot, self.fail, self.fail, section="unknown")

    def test_skip_unchanged_never_enters_renderer(self):
        with patch.object(renderer, "render_header", side_effect=AssertionError("unexpected render")):
            renderer.build(offline=True, section="tests", skip_unchanged=True)

    def test_verified_tests_do_not_fetch_jobs_for_unchanged_run(self):
        cached = self.snapshot["tests"]["Stacktris"]
        repo = {"full_name": stats.OWNER + "/Stacktris", "private":False, "default_branch":"main"}
        def get(path, **params):
            if path == "repos/" + repo["full_name"]:
                return repo
            self.assertTrue(path.endswith("/runs"), path)
            return {"workflow_runs": [{
                "id": cached["run"], "run_number": cached["run_number"], "run_attempt": cached["attempt"],
                "head_sha": cached["sha"], "path": ".github/workflows/ci.yml", "event":"push",
                "head_repository":repo, "repository":repo, "workflow_id":stats.SPECS["Stacktris"][0],
                "head_branch":"main","status":"completed","conclusion":"success"}]}
        self.assertEqual(stats.test_snapshot(get, "Stacktris", cached), cached)
