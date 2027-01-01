"""Offline checks for the evaluation harness. Run: python -m pytest eval"""
import asyncio
import json
import sys
from types import SimpleNamespace as NS

import pytest

import build_dataset
import run_eval
from scoring import extract_paths, file_recall_precision, is_fix_file, label_f1, parse_labels


def test_extract_paths():
    answer = ("The bug is in `src/requests/models.py:120` and ./requests/utils.py#L10-L20, see sessions.py.\n"
              "Call `requests.get` on v2.31.0, e.g. from https://github.com/psf/requests (README).")
    assert extract_paths(answer) == {"src/requests/models.py", "requests/utils.py", "sessions.py"}
    assert extract_paths("[ci](https://github.com/o/r/blob/main/.github/ci.yml)") == {
        "github.com/o/r/blob/main/.github/ci.yml"}
    assert extract_paths("") == set()


def test_file_recall_precision():
    truth = {"src/requests/models.py", "src/requests/utils.py"}
    assert file_recall_precision({"requests/models.py", "docs/x.py"}, truth) == (0.5, 0.5)
    assert file_recall_precision({"a/src/requests/utils.py"}, {"src/requests/utils.py"}) == (1.0, 1.0)
    assert file_recall_precision({"my_models.py"}, {"models.py"}) == (0.0, 0.0)  # not at a "/" boundary
    assert file_recall_precision(set(), truth) == (0.0, 0.0)


def test_label_f1():
    assert label_f1(["Bug", "docs"], ["bug"]) == pytest.approx(2 / 3)
    assert label_f1(["bug"], ["BUG "]) == 1.0
    assert label_f1([], ["bug"]) == label_f1(["feature"], ["bug"]) == 0.0


def test_parse_labels():
    assert parse_labels("Reasoning...\nLABELS: bug, good first issue\n") == ["bug", "good first issue"]
    assert parse_labels("LABELS: old\ntext\n**Labels:** `type: bug`, \n") == ["type: bug"]
    assert parse_labels("no such line") == []


def test_is_fix_file():
    for path in ("tests/test_models.py src/pkg/test_utils.py pkg/utils_test.go src/a.test.ts src/FooTest.java "
                 "docs/conf.py README.md CHANGELOG changelog.d/123.bugfix HISTORY.rst poetry.lock "
                 "package-lock.json go.sum .github/workflows/ci.yml .travis.yml conftest.py").split():
        assert not is_fix_file(path), path
    for path in "src/requests/models.py latest.py lib/contest.js setup.cfg Makefile".split():
        assert is_fix_file(path), path


def test_closing_refs():
    body = "Fixes #12, closes: #7 and Resolved #12.\nprefix #3, see #4, fixes owner/repo#5\n<!-- e.g. Fixes #123 -->"
    assert build_dataset.closing_refs(body) == [12, 7]
    assert build_dataset.closing_refs(None) == []


def test_duplicate_target():
    assert build_dataset.duplicate_target(["thanks!", "Duplicate of #41"], 50) == 41
    assert build_dataset.duplicate_target(["dup of #8"], 50) == 8
    assert build_dataset.duplicate_target(["this duplicates #9"], 50) == 9
    assert build_dataset.duplicate_target(["#50 is a duplicate of #50", "related to #3"], 50) is None


class FakeRepo:
    """Issues 1 and 41 are closed issues, 2 is a pull request, everything else is missing."""

    def get_issue(self, number):
        if number not in (1, 2, 41):
            raise build_dataset.GithubException(404, {"message": "Not Found"}, {})
        return NS(number=number, title="Crash", body="x" * 7000, state="closed", labels=[NS(name="bug")],
                  pull_request=NS() if number == 2 else None)

    def get_pull(self, number):
        files = ["src/a.py", "tests/test_a.py"] if number == 10 else ["docs/a.md"]
        return NS(base=NS(sha="abc123"), get_files=lambda: [NS(filename=name) for name in files])


def test_collect_fixes_and_duplicates():
    hits = {
        "is:pr": [NS(number=10, body="Fixes #2, fixes #1"),   # 2 is a pull request, so the case is issue 1
                  NS(number=11, body="Fixes #41"),            # only touches docs: skipped
                  NS(number=12, body="no closing keyword")],
        "is:issue": [NS(number=50, comments=1, get_comments=lambda: [NS(body="Duplicate of #41")]),
                     NS(number=51, comments=1, get_comments=lambda: [NS(body="duplicate of #2")]),  # a pull request
                     NS(number=52, comments=0)],
    }
    gh = NS(search_issues=lambda query, **_: next(found for kind, found in hits.items() if kind in query))
    assert build_dataset.collect_fixes(gh, FakeRepo(), "o/r", 5) == [{
        "issue_number": 1, "title": "Crash", "body": "x" * 6000, "pr_number": 10,
        "base_sha": "abc123", "fix_files": ["src/a.py"], "labels": ["bug"]}]
    assert build_dataset.collect_duplicates(gh, FakeRepo(), "o/r", 5) == [{"issue_number": 50, "duplicate_of": 41}]


def test_eval_duplicates(monkeypatch):
    replies = {50: {"candidates": [{"number": n} for n in (7, 8, 9, 41)]},
               51: {"candidates": [{"number": 41}]},
               52: {"error": True, "code": "NOT_FOUND", "message": "gone"}}
    monkeypatch.setattr(run_eval.server, "find_similar_issues", lambda repo, number, n: json.dumps(replies[number]))
    monkeypatch.setattr(run_eval.time, "sleep", lambda seconds: None)
    rows = []
    run_eval.eval_duplicates("o/r", [{"issue_number": n, "duplicate_of": 41} for n in (50, 51, 52)], rows)
    assert [row.get("recall_at_3") for row in rows] == [False, True, None]
    assert run_eval.summarize(rows) == {"cases": 3, "errors": 1, "recall_at_8": 1.0, "recall_at_3": 0.5}


def test_model_sections_with_a_fake_agent(monkeypatch):
    prompts = []

    async def fake_run(agent, prompt):
        prompts.append((agent, prompt))
        if "Second" in prompt:
            raise ValueError("Missing key")
        return "Fix `pkg/a.py` and tests/test_a.py.\nLABELS: Bug, docs" if "First" in prompt else ""

    monkeypatch.setitem(sys.modules, "run_once", NS(run=fake_run))
    monkeypatch.setattr(run_eval, "_mcp_server_down", lambda: "")
    case = {"body": "It {breaks}.", "base_sha": "abc123", "fix_files": ["src/pkg/a.py", "src/pkg/b.py"]}
    data = {"repo": "o/r", "repo_labels": ["bug", "docs"], "duplicates": [], "fixes": [
        {**case, "issue_number": 1, "title": "First", "labels": ["bug"]},
        {**case, "issue_number": 2, "title": "Second", "labels": ["bug"]},
        {**case, "issue_number": 3, "title": "Third", "labels": []}]}
    results = {}
    asyncio.run(run_eval.run_sections(data, ["localization", "labels"], None, results))

    agent, prompt = prompts[0]
    assert agent == "github_bug_fixer" and "o/r" in prompt and "abc123" in prompt and "It {breaks}." in prompt
    assert prompts[-1][0] == "issue_triage" and "bug, docs" in prompts[-1][1]
    first, second, third = results["localization"]
    assert (first["recall"], first["precision"], first["named"]) == (0.5, 1.0, ["pkg/a.py"])
    assert second == {"issue_number": 2, "error": "ValueError: Missing key"}
    # An empty answer is a failed model call, so it is an error and stays out of the means.
    assert third == {"issue_number": 3, "error": "RuntimeError: the model returned no answer"}
    assert run_eval.summarize(results["localization"]) == {
        "cases": 3, "errors": 2, "recall": 0.5, "precision": 1.0, "any_fix_file_named": 1}
    assert [row["issue_number"] for row in results["labels"]] == [1, 2]  # issue 3 has no labels
    assert run_eval.summarize(results["labels"]) == {"cases": 2, "errors": 1, "f1": pytest.approx(0.667)}
    assert run_eval.summarize([second])["first_error"] == "ValueError: Missing key"

    # With no MCP server the model sections are refused, after duplicates has run.
    monkeypatch.setattr(run_eval, "_mcp_server_down", lambda: "http://localhost:8081/mcp (refused)")
    with pytest.raises(SystemExit, match="Skipped labels"):
        asyncio.run(run_eval.run_sections(data, ["duplicates", "labels"], None, results := {}))
    assert results == {"duplicates": []}
