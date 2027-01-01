"""Offline checks for the tool logic. Run: python -m pytest mcp_server"""
import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from github import UnknownObjectException

import main


class Results(list):
    """Stands in for PyGithub's paginated search results, which raise
    IndexError when an empty result is sliced."""
    totalCount = property(len)

    def __getitem__(self, index):
        if isinstance(index, slice) and not self:
            raise IndexError("list index out of range")
        return super().__getitem__(index)


def _ago(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def _hit(number, title, body="", days=10, is_pr=False, association="CONTRIBUTOR", timeline=()):
    return NS(number=number, title=title, body=body, state="open", html_url=f"u/{number}",
              user=NS(login="someone"), created_at=_ago(days), updated_at=_ago(days),
              assignees=[], labels=[], pull_request=NS() if is_pr else None,
              author_association=association, state_reason=None,
              get_timeline=lambda: [NS(raw_data=e) for e in timeline])


class FakeRepo:
    default_branch = "main"
    owner = NS(login="octo")

    def __init__(self, files=None, issues=()):
        self.files = files or {}
        self.issues = list(issues)
        self.updated = None
        self.refs = set()
        self.issue_labels = []
        self.searches = {}

    def get_git_tree(self, ref, recursive=False):
        return NS(tree=[NS(path=path, type="blob", size=len(data)) for path, data in self.files.items()],
                  truncated=False)

    def search_issues(self, query):
        for fragment, hits in self.searches.items():
            if fragment in query:
                return Results(hits)
        return Results()

    def get_contents(self, path, ref=None):
        if path not in self.files:
            raise UnknownObjectException(404, {"message": "Not Found"}, {})
        data = self.files[path]
        return NS(path=path, size=len(data), sha="abc", decoded_content=data)

    def get_issues(self, **_):
        return self.issues

    def get_issue(self, number):
        return NS(number=number, title="Crash on empty input", html_url="u", body="",
                  labels=[NS(name=name) for name in self.issue_labels],
                  add_to_labels=lambda *names: setattr(self, "labelled", names))

    def get_git_ref(self, ref):
        if ref not in self.refs:
            raise UnknownObjectException(404, {"message": "Not Found"}, {})

    def create_git_ref(self, ref, sha):
        self.refs.add(ref.removeprefix("refs/"))

    def get_branch(self, name):
        return NS(commit=NS(sha="base-sha"))

    def update_file(self, path, message, content, sha, branch):
        self.updated = (path, content, branch)
        return {"commit": NS(sha="new-sha")}

    def get_labels(self):
        return [NS(name="bug"), NS(name="Needs Info")]

    def get_pulls(self, **_):
        return []

    def create_pull(self, **kw):
        self.pr = kw
        return NS(number=7, html_url="pr-url")


@pytest.fixture
def repo(monkeypatch):
    r = FakeRepo()
    monkeypatch.setattr(main, "_github", lambda: NS(get_repo=lambda name: r, search_issues=r.search_issues))
    main._repo.cache_clear()
    return r


def _issue(number, is_pr=False):
    ts = NS(isoformat=lambda: "2027-01-01T00:00:00")
    return NS(number=number, title=f"t{number}", body="b", labels=[], state="open", comments=0,
              created_at=ts, updated_at=ts, html_url="u", user=NS(login="a"),
              pull_request=NS() if is_pr else None)


def test_missing_token_is_a_config_error(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(main, "_gh_client", None)
    main._repo.cache_clear()
    assert json.loads(main.get_issue_details("o/r", 1))["code"] == "CONFIG_ERROR"


def test_missing_file_is_not_found(repo):
    assert json.loads(main.get_file_content("o/r", "nope.py"))["code"] == "NOT_FOUND"


def test_list_issues_skips_pull_requests(repo):
    repo.issues = [_issue(1, is_pr=True), _issue(2), _issue(3, is_pr=True), _issue(4)]
    out = json.loads(main.list_repo_issues("o/r"))
    assert [i["number"] for i in out["issues"]] == [2, 4]


def test_file_is_read_in_numbered_pages(repo):
    repo.files["big.py"] = "\n".join(f"line{n}" for n in range(1, 1001)).encode()
    first = json.loads(main.get_file_content("o/r", "big.py"))
    assert first["content"].startswith("1: line1\n")
    assert (first["end_line"], first["next_start_line"], first["total_lines"]) == (400, 401, 1000)
    last = json.loads(main.get_file_content("o/r", "big.py", start_line=801))
    assert last["content"].endswith("1000: line1000") and last["next_start_line"] is None


def test_binary_file_is_rejected(repo):
    repo.files["logo.png"] = b"\x89PNG\xff\xfe"
    assert json.loads(main.get_file_content("o/r", "logo.png"))["code"] == "BINARY_FILE"


def test_fix_pr_replaces_one_snippet_and_keeps_crlf(repo):
    repo.files["a.py"] = b"def f(x):\r\n    return x.strip()\r\n"
    out = json.loads(main.create_fix_pr(
        "o/r", 12, "a.py", "    return x.strip()\n", "    return (x or '').strip()\n", "x can be None"))
    assert out["pr_url"] == "pr-url" and out["branch"] == "bugfix/issue-12"
    assert repo.updated == ("a.py", "def f(x):\r\n    return (x or '').strip()\r\n", "bugfix/issue-12")
    assert repo.pr["base"] == "main" and "Fixes #12" in repo.pr["body"]


@pytest.mark.parametrize("old, code", [("missing()", "SNIPPET_NOT_FOUND"), ("x = 1", "SNIPPET_NOT_UNIQUE")])
def test_fix_pr_refuses_ambiguous_edits(repo, old, code):
    repo.files["a.py"] = b"x = 1\nx = 1\n"
    assert json.loads(main.create_fix_pr("o/r", 1, "a.py", old, "y", "why"))["code"] == code
    assert repo.updated is None


def test_fix_pr_is_a_draft_and_refuses_starter_issues(repo):
    repo.files["a.py"] = b"x = 1\n"
    json.loads(main.create_fix_pr("o/r", 5, "a.py", "x = 1", "x = 2", "why"))
    assert repo.pr["draft"] is True and "AI-Generated: yes" in repo.pr["body"]

    repo.updated, repo.issue_labels = None, ["Good First Issue"]
    out = json.loads(main.create_fix_pr("o/r", 5, "a.py", "x = 1", "x = 2", "why"))
    assert out["code"] == "POLICY_BLOCKED" and repo.updated is None


def test_local_search_greps_the_checkout(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "auth.py").write_text("def prepare_auth(self, auth):\n    return auth\n")
    (tmp_path / "notes.md").write_text("prepare the release\nauth tokens expire\n")
    for cmd in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True)
    monkeypatch.setattr(main, "LOCAL_REPO_PATH", str(tmp_path))
    monkeypatch.setattr(main, "LOCAL_REPO_NAME", "o/r")

    exact = json.loads(main.search_code("O/R", "def prepare_auth language:python"))
    assert exact["source"] == "local checkout"
    assert [m["path"] for m in exact["matches"]] == ["src/auth.py"]
    assert exact["matches"][0]["fragments"][0].startswith("1:def prepare_auth")
    # No line holds the phrase, so it falls back to lines holding every word.
    assert json.loads(main.search_code("o/r", "auth self"))["matches"][0]["path"] == "src/auth.py"
    assert json.loads(main.search_code("o/r", "no_such_symbol"))["total_found"] == 0


def test_similar_issues_are_ranked_by_shared_wording(repo):
    repo.get_issue = lambda number: NS(
        number=7, title="JSONDecodeError when response body is empty", created_at=_ago(5),
        body="Calling resp.json() raises JSONDecodeError on an empty body")
    repo.searches = {"is:issue": [
        _hit(7, "JSONDecodeError when response body is empty"),
        _hit(3, "Add retry option to session"),
        _hit(9, "resp.json() raises JSONDecodeError for empty body", "empty response body crashes json()"),
    ]}
    out = json.loads(main.find_similar_issues("o/r", 7))
    assert [c["number"] for c in out["candidates"]] == [9, 3]      # itself is left out
    assert out["candidates"][0]["score"] > out["candidates"][1]["score"]


CLAIM = {"event": "commented", "body": "Can I work on this?", "user": {"login": "newbie"}}
LINKED_PR = {"event": "cross-referenced", "source": {"issue": {"number": 44, "state": "open", "pull_request": {}}}}


def test_availability_reads_claims_and_linked_pull_requests():
    fresh = {**CLAIM, "created_at": _ago(2).isoformat()}
    old = {**CLAIM, "created_at": _ago(60).isoformat()}
    chatter = {"event": "commented", "body": "Same here on 2.1", "user": {"login": "x"}, "created_at": _ago(1).isoformat()}

    assert main._claim_status(_hit(1, "t", timeline=[chatter]))["available"] is True
    assert main._claim_status(_hit(1, "t", timeline=[old]))["available"] is True        # the claim lapsed
    taken = main._claim_status(_hit(1, "t", timeline=[fresh]))
    assert taken["available"] is False and taken["claims"][0]["user"] == "newbie"
    linked = main._claim_status(_hit(1, "t", timeline=[LINKED_PR]))
    assert linked["available"] is False and linked["open_pull_requests"] == [44]


def test_queue_puts_urgent_and_first_timer_items_on_top(repo):
    repo.searches = {
        "comments:0":  [_hit(2, "Crash on startup after upgrade", days=3), _hit(1, "Typo in docs", days=300)],
        "review:none": [_hit(12, "Add flag", days=2, is_pr=True, association="FIRST_TIME_CONTRIBUTOR"),
                        _hit(11, "Fix typo", days=12, is_pr=True, association="FIRST_TIME_CONTRIBUTOR"),
                        _hit(10, "Security fix", days=900, is_pr=True, association="FIRST_TIME_CONTRIBUTOR")],
        "good first issue": [_hit(20, "Add a flag", timeline=[{**CLAIM, "created_at": _ago(1).isoformat()}])],
    }
    queue = json.loads(main.maintainer_queue("o/r"))
    # Urgent and recent first, then the recent newcomer who has waited longest.
    # The 900-day-old pull request is backlog, not today's work.
    assert [i["number"] for i in queue["top_three"]] == [2, 11, 12]
    assert queue["totals"]["unanswered"] == 2 and queue["starter_issues"][0]["available"] is False

    report = main.queue_markdown("o/r")
    assert "1. #2 Crash on startup after upgrade" in report
    assert "#11 Fix typo — 12 days, first-time contributor" in report
    assert "#20 Add a flag — 1 claim(s), newest 1 days ago" in report
    assert "no AI involved" in report


def test_contribution_rules_surface_the_ai_policy(repo):
    repo.files = {
        "CONTRIBUTING.md": b"Run `make test`.\nDo not submit LLM generated patches.\n",
        ".github/PULL_REQUEST_TEMPLATE.md": b"## What changed\n",
        "src/contributing_helpers.py": b"x = 1\n",
        "README.md": b"hello\n",
    }
    out = json.loads(main.get_contribution_rules("o/r"))
    assert out["files_found"] == ["CONTRIBUTING.md", ".github/PULL_REQUEST_TEMPLATE.md"]
    assert out["ai_policy_lines"] == ["CONTRIBUTING.md: Do not submit LLM generated patches."]


def test_labels_are_matched_to_existing_ones_and_never_created(repo):
    out = json.loads(main.add_labels("o/r", 3, ["BUG", "needs info", "invented-label"]))
    assert repo.labelled == ("bug", "Needs Info")
    assert out["applied"] == ["bug", "Needs Info"] and out["unknown_labels"] == ["invented-label"]


def test_write_tools_are_off_by_default():
    names = {t.name for t in asyncio.run(main.mcp.list_tools())}
    assert {"search_code", "search_issues", "find_similar_issues", "maintainer_queue",
            "check_issue_availability", "get_contribution_rules"} <= names
    assert main.ALLOW_WRITES or not names & {"add_labels", "post_fix_comment", "create_fix_pr"}
