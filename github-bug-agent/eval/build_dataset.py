"""Build an evaluation dataset from a repository's own history.

    python build_dataset.py OWNER/REPO --limit 30 -o data/owner__repo.json

Needs GITHUB_TOKEN. Costs about 3 API calls per pull request or issue examined.
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from github import GithubException

from scoring import is_fix_file

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp_server"))

MAX_FIX_FILES = 8
MAX_BODY_CHARS = 6000
SCAN_PER_CASE = 10  # search hits examined per case wanted, before giving up

_CLOSES = re.compile(r"\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?):?\s+#(\d+)", re.I)
# ponytail: "not a duplicate of #5" also matches. Read the timeline's
# marked_as_duplicate events instead if bad pairs show up in the data.
_DUPLICATE = re.compile(r"\b(?:dup(?:licate)? of|duplicates)\s+#(\d+)", re.I)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)  # PR templates hide examples like "Fixes #123" in these


def closing_refs(pr_body: str | None) -> list[int]:
    """Issue numbers a pull request body says it closes, in order, without repeats."""
    body = _HTML_COMMENT.sub("", pr_body or "")
    return list(dict.fromkeys(int(n) for n in _CLOSES.findall(body)))


def duplicate_target(comments: list[str], issue_number: int) -> int | None:
    """The first other issue the comments call this issue a duplicate of."""
    numbers = (int(n) for text in comments for n in _DUPLICATE.findall(text or ""))
    return next((n for n in numbers if n != issue_number), None)


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _search(gh, query: str, max_hits: int, **order):
    """Yield up to max_hits results, pausing at each page: search allows 30 requests a minute."""
    for i, hit in enumerate(gh.search_issues(query, **order)):
        if i >= max_hits:
            return
        if i and i % 30 == 0:
            time.sleep(3)
        yield hit


def _real_issue(repo, number: int):
    """The issue, or None if the number is missing, deleted or a pull request."""
    try:
        issue = repo.get_issue(number)
    except GithubException as e:
        if e.status not in (404, 410):
            raise
        return None
    return issue if issue.pull_request is None else None


def collect_fixes(gh, repo, repo_name: str, limit: int) -> list[dict]:
    fixes, seen = [], set()
    query = f"repo:{repo_name} is:pr is:merged linked:issue"
    try:
        for hit in _search(gh, query, limit * SCAN_PER_CASE, sort="updated", order="desc"):
            if len(fixes) >= limit:
                break
            # One case per pull request: the first closed issue it names.
            issues = (_real_issue(repo, n) for n in closing_refs(hit.body) if n not in seen)
            issue = next((i for i in issues if i is not None and i.state == "closed"), None)
            if issue is None:
                continue
            seen.add(issue.number)
            pr = repo.get_pull(hit.number)
            fix_files = [f.filename for f in pr.get_files() if is_fix_file(f.filename)]
            if not 0 < len(fix_files) <= MAX_FIX_FILES:
                continue
            fixes.append({
                "issue_number": issue.number, "title": issue.title, "body": (issue.body or "")[:MAX_BODY_CHARS],
                "pr_number": hit.number, "base_sha": pr.base.sha, "fix_files": fix_files,
                "labels": [label.name for label in issue.labels],
            })
            _log(f"fix {len(fixes)}/{limit}: issue #{issue.number}, PR #{hit.number}, {len(fix_files)} file(s)")
    except GithubException as e:  # usually the rate limit: keep what was collected
        _log(f"stopped early: {e}")
    return fixes


def collect_duplicates(gh, repo, repo_name: str, limit: int) -> list[dict]:
    duplicates = []
    try:
        for hit in _search(gh, f"repo:{repo_name} is:issue is:closed duplicate", limit * SCAN_PER_CASE):
            if len(duplicates) >= limit:
                break
            if not hit.comments:
                continue
            target = duplicate_target([c.body for c in hit.get_comments()], hit.number)
            # find_similar_issues only returns issues, so an original that is a pull request cannot be scored.
            if target is None or _real_issue(repo, target) is None:
                continue
            duplicates.append({"issue_number": hit.number, "duplicate_of": target})
            _log(f"duplicate {len(duplicates)}/{limit}: #{hit.number} -> #{target}")
    except GithubException as e:  # usually the rate limit: keep what was collected
        _log(f"stopped early: {e}")
    return duplicates


def build(repo_name: str, limit: int) -> dict:
    from main import _github  # mcp_server/main.py; imported here so the helpers above load without it

    gh = _github()
    repo = gh.get_repo(repo_name)
    return {
        "repo": repo_name,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repo_labels": [label.name for label in repo.get_labels()],
        "fixes": collect_fixes(gh, repo, repo_name, limit),
        "duplicates": collect_duplicates(gh, repo, repo_name, limit),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build an evaluation dataset from a repository's history.")
    parser.add_argument("repo", help="OWNER/REPO")
    parser.add_argument("--limit", type=int, default=30, help="most cases of each kind (default 30)")
    parser.add_argument("-o", "--output", help="default: data/owner__repo.json")
    args = parser.parse_args()
    try:
        dataset = build(args.repo, args.limit)
    except (EnvironmentError, GithubException) as e:
        sys.exit(f"Could not build the dataset: {e}")
    out = Path(args.output or f"data/{args.repo.replace('/', '__')}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dataset, indent=2), encoding="utf-8")
    _log(f"{len(dataset['fixes'])} fixes and {len(dataset['duplicates'])} duplicates written to {out}")
