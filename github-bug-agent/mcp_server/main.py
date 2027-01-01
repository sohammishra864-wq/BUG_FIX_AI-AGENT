import os
import json
import functools
import itertools
import logging
import re
import subprocess
from datetime import datetime, timedelta, timezone

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from github import Auth, Github, GithubException, GithubRetry, UnknownObjectException, RateLimitExceededException

mcp = MCPServer("github-bug-tools")
log = logging.getLogger("github-bug-tools")

# Write tools (labels, comment, pull request) act as the token's owner, so they are opt-in.
ALLOW_WRITES = os.getenv("ALLOW_WRITES", "").lower() in ("1", "true", "yes")

MAX_COMMENTS = 30          # newest comments returned by get_issue_details
MAX_TREE_ENTRIES = 500     # entries returned by a recursive listing
MAX_LINES = 400            # lines per get_file_content page
MAX_PAGE_CHARS = 20000     # characters per get_file_content page
MAX_FILE_BYTES = 1_000_000 # GitHub's contents API returns no body above 1 MB
MAX_RULE_FILES = 4         # files returned by get_contribution_rules
MAX_RULE_CHARS = 6000      # characters per contribution-rules file
CLAIM_FRESH_DAYS = 21      # a "can I work on this?" comment older than this no longer holds an issue
MAX_BODY_CHARS = 20000     # characters of an issue body returned by get_issue_details
MAX_COMMENT_CHARS = 4000   # characters of each comment returned by get_issue_details
MAX_TIMELINE_EVENTS = 300  # timeline events read when checking who is on an issue
QUEUE_LABEL = "maintainer-queue"  # the label the Action puts on it; only maintainers can add labels
RECENT_DAYS = 30           # urgent and first-timer items must be this new to lead the queue's top three
DUPLICATE_WINDOW_DAYS = 180  # find_similar_issues also looks at the issues filed this recently

# When the repository is checked out locally (the GitHub Action does this),
# search_code greps the checkout: no rate limit, and it sees every file.
LOCAL_REPO_PATH = os.getenv("LOCAL_REPO_PATH", "")
LOCAL_REPO_NAME = os.getenv("LOCAL_REPO_NAME", "")

# The repositories the tools may touch, as "owner/repo,owner/other". Empty means
# any repository the token can see. Set it whenever the token can read private
# repositories: text in an issue can talk a model into asking for another one.
ALLOWED_REPOS = frozenset(r.strip().lower() for r in os.getenv("ALLOWED_REPOS", "").split(",") if r.strip())

_REPO_NAME = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
_REF = re.compile(r"[\w][\w./-]*")
_SCOPE_QUALIFIER = re.compile(r"^-?(repo|org|user|owner):", re.I)   # would widen a search beyond the repository
_STARTER_LABEL = re.compile(r"good[ _-]?first[ _-]?(issue|bug)|first[ _-]?timers?[ _-]?only|good[ _-]?for[ _-]?beginners?", re.I)
# Someone saying they will do the work, in the first person.
_CLAIM = re.compile(
    r"\b(?:can|could|may|might) i (?:please )?(?:take|work on|pick up|pick|try|have|tackle|do) (?:this|it|that)"
    r"|\bi(?:'d| would) (?:like|love) to (?:work on|take|fix|tackle|pick up|try|contribute|do|implement) "
    r"|\bi(?:'ll| will| can|'m going to| am going to) (?:take|work on|fix|pick up|tackle|handle|do) (?:this|it|that)"
    r"|\bi(?:'m| am) (?:working on|taking) (?:this|it|that|a fix|a pr|a patch)"
    r"|\bworking on (?:a fix|a pr|a patch)\b"
    r"|\bassign (?:this |it )?to me\b"
    r"|^\s*/assign\b",
    re.I | re.M,
)
_UNCLAIM = re.compile(r"no longer|not working on|stopped working|won'?t be able|can'?t work on|unassign me", re.I)
_RULE_FILES = re.compile(
    r"(^|/)(?:(?:contributing|ai[_-]?policy|ai[_-]?usage|pull_request_template)[^/]*\.(?:md|rst|txt)|contributing)$"
    r"|(^|/)pull_request_template/[^/]+\.md$",
    re.I,
)
_AI_WORDS = re.compile(
    r"\bAI\b|(?i:\b(?:ai[- ](?:generated|assisted|written|tools?)|llms?|copilot|chatgpt|claude|gemini|generative"
    r"|machine[- ]generated|artificial intelligence|language models?)\b)"
)
_SEARCH_QUALIFIER = re.compile(r"^(language|path|extension|filename|repo|org|user|in|size|fork):", re.I)
_STOPWORDS = frozenset(
    "a an the is are was were be been to of in on at for with and or not no it its this that "
    "when while after before from by as if then than so i we you my our can cannot does do did "
    "get got gets use using used error errors issue bug problem fail fails failed failing "
    "doesnt dont wont work works working should would could have has had".split()
)

class ConfigError(EnvironmentError):
    """The server is not set up: no token."""


class RefusedInput(ValueError):
    """An argument the tools will not act on. `code` becomes the error code."""
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code, self.hint = code, hint


def _check_repo(repo_name: str) -> str:
    if not _REPO_NAME.fullmatch(repo_name or ""):
        raise RefusedInput("INVALID_INPUT", "repo_name must be exactly 'owner/repo'.")
    if ALLOWED_REPOS and repo_name.lower() not in ALLOWED_REPOS:
        raise RefusedInput("REPO_NOT_ALLOWED", f"This server is not allowed to access '{repo_name}'.",
                           "Allowed repositories: " + ", ".join(sorted(ALLOWED_REPOS)))
    return repo_name


def _check_path(path: str) -> str:
    """A path inside the repository. '..' would climb out of it: the HTTP
    client resolves dot segments, so the request would reach another repository."""
    parts = (path or "").replace("\\", "/").split("/")
    if ".." in parts or (path or "").startswith("/") or any(ord(c) < 32 for c in path or ""):
        raise RefusedInput("INVALID_INPUT", "The path must stay inside the repository: no '..' and no leading '/'.")
    return path


def _check_ref(ref: str) -> str:
    if ref and (not _REF.fullmatch(ref) or ".." in ref):
        raise RefusedInput("INVALID_INPUT", "ref must be a branch name, tag or commit SHA.")
    return ref


def _scoped(query: str) -> str:
    """A search query without qualifiers that would reach other repositories."""
    return " ".join(word for word in (query or "").split() if not _SCOPE_QUALIFIER.match(word))


def _in_repo(results, repo_name: str, n: int) -> list:
    """The first n search results that really belong to the repository."""
    prefix = f"https://github.com/{repo_name}/".lower()
    return [hit for hit in _first(results, n) if hit.html_url.lower().startswith(prefix)]


def _is_pr(item) -> bool:
    # Not item.pull_request: for a plain issue that key is absent from the
    # response, so reading it costs one more API request per issue.
    return "/pull/" in item.html_url


_gh_client: Github | None = None

def _github() -> Github:
    global _gh_client
    if _gh_client is None:
        token = os.getenv("GITHUB_TOKEN")
        if not token:
            raise ConfigError(
                "GITHUB_TOKEN is not set. "
                "Create one at https://github.com/settings/tokens with 'repo' scope."
            )
        # PyGithub's default sleeps until the rate limit resets (up to an hour).
        # Fail within seconds instead, so the caller gets RATE_LIMITED.
        _gh_client = Github(auth=Auth.Token(token), retry=GithubRetry(total=3, max_rate_limit_wait=10))
    return _gh_client


@functools.lru_cache(maxsize=256)
def _repo(repo_name: str):
    # Cached so each tool call does not spend a request re-fetching the repo:
    # the shared token's rate limit (5,000 requests/hour) is the scaling ceiling.
    return _github().get_repo(_check_repo(repo_name))


def _error(code: str, message: str, hint: str = "") -> str:
    payload = {"error": True, "code": code, "message": message}
    if hint:
        payload["hint"] = hint
    return json.dumps(payload, indent=2)


def _handle_github_errors(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except UnknownObjectException:
            return _error("NOT_FOUND", "The requested resource was not found or is not accessible.",
                          "Check the repo name, path, or issue number.")
        except RateLimitExceededException:
            return _error("RATE_LIMITED", "GitHub API rate limit exceeded.",
                          "Wait a minute and retry. Code search allows about 10 requests per minute.")
        except GithubException as e:
            msg = e.data.get("message", str(e)) if isinstance(e.data, dict) else str(e)
            if e.status == 401:
                return _error("CONFIG_ERROR", "GitHub rejected the token.", "Check that GITHUB_TOKEN is valid and not expired.")
            if e.status == 429:
                return _error("RATE_LIMITED", "GitHub API rate limit exceeded.", "Wait a minute and retry.")
            if e.status == 403 or "Resource not accessible" in msg:
                return _error("PERMISSION_DENIED", msg, "The token needs 'repo' scope and write access to this repository.")
            return _error("GITHUB_API_ERROR", msg)
        except RefusedInput as e:
            return _error(e.code, str(e), e.hint)
        except ConfigError as e:
            return _error("CONFIG_ERROR", str(e))
        except requests.exceptions.RetryError:
            # GitHub kept answering "slow down" (a Retry-After header) until the retries ran out.
            return _error("RATE_LIMITED", "GitHub asked to slow down and the retries ran out.", "Wait a minute and retry.")
        except requests.exceptions.RequestException as e:
            return _error("GITHUB_API_ERROR", f"Could not reach GitHub: {type(e).__name__}.", "Check the network and retry.")
        except Exception as e:
            log.exception("%s failed", func.__name__)
            return _error("UNEXPECTED_ERROR", str(e))
    return wrapper


def _first(results, n: int) -> list:
    """The first n search results. Slicing PyGithub's paginated results raises
    IndexError when there are none, so iterate instead."""
    return list(itertools.islice(results, n))


def _tokens(text: str) -> list[str]:
    """Distinct meaningful words, in order of first appearance."""
    seen, out = set(), []
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_.]{2,}", text or ""):
        low = word.lower().strip(".")
        if low not in _STOPWORDS and low not in seen:
            seen.add(low)
            out.append(word.strip("."))
    return out


def _overlap(a: str, b: str) -> float:
    """Share of distinct words two texts have in common (Jaccard), 0 to 1."""
    ta, tb = {t.lower() for t in _tokens(a)}, {t.lower() for t in _tokens(b)}
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


# Strings found in one report only, so useless for finding another: hashes,
# addresses, host names, file names of attachments.
_NOISE = re.compile(r"^(?:[0-9a-fx]{7,}|.*\.(?:com|org|net|io|dev|cgi|html?|png|jpe?g|gif|log|txt))$", re.I)


def _symbols(text: str) -> list[str]:
    """Code identifiers and version numbers in a text: `resp.json`,
    `RequestsCookieJar`, `ssl_context`, `2.32.3`."""
    names = [t for t in _tokens(text)
             if re.search(r"_|[a-z][A-Z]|[A-Za-z]\.[A-Za-z]", t) and not _NOISE.match(t)]
    versions = re.findall(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*)(?![\w.])", text or "")
    return list(dict.fromkeys(names + versions))


def _similarity(title_a: str, body_a: str, title_b: str, body_b: str) -> float:
    """How alike two reports are, 0 to 1. Titles count as much as the
    whole text, and each shared identifier or version number adds a little."""
    shared = ({t.lower() for t in _symbols(f"{title_a}\n{body_a}")}
              & {t.lower() for t in _symbols(f"{title_b}\n{body_b}")})
    return min(1.0, 0.5 * _overlap(title_a, title_b)
               + 0.5 * _overlap(f"{title_a}\n{body_a}", f"{title_b}\n{body_b}")
               + 0.05 * min(len(shared), 6))


def _days_since(when: datetime) -> int:
    return (datetime.now(timezone.utc) - when).days


def _claim_status(issue) -> dict:
    """Who, if anyone, is already on an issue: assignees, open pull requests
    that reference it, and recent "can I work on this?" comments."""
    claims, open_prs = [], []
    for event in _first(issue.get_timeline(), MAX_TIMELINE_EVENTS):
        data = event.raw_data
        body = data.get("body") or ""
        if data.get("event") == "commented" and _CLAIM.search(body) and not _UNCLAIM.search(body):
            when = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
            claims.append({"user": (data.get("user") or {}).get("login", "unknown"), "days_ago": _days_since(when)})
        elif data.get("event") == "cross-referenced":
            source = (data.get("source") or {}).get("issue") or {}
            if "pull_request" in source and source.get("state") == "open":
                open_prs.append(source.get("number"))
    assignees = [a.login for a in issue.assignees]
    fresh = [c for c in claims if c["days_ago"] <= CLAIM_FRESH_DAYS]
    return {
        "assignees":          assignees,
        "open_pull_requests": open_prs,
        "claims":             claims,
        "available":          not assignees and not open_prs and not fresh,
    }


def _git_grep(patterns: list[str]) -> dict[str, list[str]]:
    """Lines of the local checkout that contain every pattern, by file path."""
    # core.quotePath=false: print non-ASCII file names as they are, not escaped.
    cmd = ["git", "-c", "core.quotePath=false", "-C", LOCAL_REPO_PATH, "grep", "-n", "-I", "-i", "-F"]
    for i, pattern in enumerate(patterns):
        cmd += (["--and"] if i else []) + ["-e", pattern]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if done.returncode not in (0, 1):   # 1 means no match; anything else means git could not search
        raise subprocess.CalledProcessError(done.returncode, "git grep", stderr=done.stderr)
    hits: dict[str, list[str]] = {}
    for line in done.stdout.splitlines():
        path, _, rest = line.partition(":")
        hits.setdefault(path, []).append(rest[:200])
    return hits


def _local_search(repo_name: str, query: str, max_results: int) -> str:
    words = [w for w in query.split() if not _SEARCH_QUALIFIER.match(w)]
    # The exact phrase first; if nothing matches, lines containing every word.
    hits = _git_grep([" ".join(words)]) if words else {}
    if not hits and len(words) > 1:
        hits = _git_grep(words)
    ranked = sorted(hits.items(), key=lambda kv: -len(kv[1]))[:max_results]
    return json.dumps({
        "repo":        repo_name,
        "query":       query,
        "source":      "local checkout",
        "total_found": len(hits),
        "matches":     [{"path": path, "fragments": lines[:5]} for path, lines in ranked],
    }, indent=2)


def _read_text(repo, file_path: str, ref: str):
    """Returns (file_obj, text, None) or (None, None, error_json)."""
    file_obj = repo.get_contents(file_path, ref=ref)
    if isinstance(file_obj, list):
        listing = [{"path": f.path, "type": f.type} for f in file_obj]
        return None, None, _error(
            "PATH_IS_DIRECTORY",
            f"'{file_path}' is a directory, not a file.",
            f"Use list_repo_files to browse it. Contents: {json.dumps(listing)}",
        )
    if file_obj.size > MAX_FILE_BYTES:
        return None, None, _error(
            "FILE_TOO_LARGE",
            f"'{file_path}' is {file_obj.size} bytes; files over 1 MB cannot be read.",
            "Use search_code to find the relevant part, or pick a different file.",
        )
    try:
        return file_obj, file_obj.decoded_content.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, None, _error(
            "BINARY_FILE",
            f"'{file_path}' appears to be a binary file and cannot be read as text.",
            "Try a different file.",
        )


@mcp.tool()
@_handle_github_errors
def list_repo_issues(repo_name: str, label: str = "bug", max_issues: int = 5) -> str:
    """
    List open GitHub issues filtered by label. Pull requests are excluded.

    Args:
        repo_name:  Full repo, e.g. 'owner/repo'
        label:      Label to filter by (default: 'bug'). Use '' for all open issues.
        max_issues: Max results to return (default: 5, max: 20)

    Returns:
        JSON with repo metadata and a list of matching issues.
    """
    max_issues = max(1, min(max_issues, 20))
    repo = _repo(repo_name)

    kwargs = {"state": "open"}
    if label:
        kwargs["labels"] = [label]

    issues = []
    for issue in repo.get_issues(**kwargs):
        if _is_pr(issue):  # the issues API also returns pull requests
            continue
        issues.append({
            "number":       issue.number,
            "title":        issue.title,
            "body_preview": (issue.body or "")[:400].strip(),
            "labels":       [lb.name for lb in issue.labels],
            "state":        issue.state,
            "comments":     issue.comments,
            "created_at":   issue.created_at.isoformat(),
            "updated_at":   issue.updated_at.isoformat(),
            "url":          issue.html_url,
            "author":       issue.user.login if issue.user else "unknown",
        })
        if len(issues) >= max_issues:
            break

    return json.dumps({
        "repo":           repo_name,
        "default_branch": repo.default_branch,
        "total_found":    len(issues),
        "label_filter":   label or "none",
        "issues":         issues,
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def get_issue_details(repo_name: str, issue_number: int) -> str:
    """
    Get full details of a specific GitHub issue, with its newest 30 comments.

    Args:
        repo_name:    Full repo, e.g. 'owner/repo'
        issue_number: Issue number (integer)

    Returns:
        JSON with full issue body, labels, assignees, and comments.
        'comments_omitted' counts older comments that were left out.
    """
    repo = _repo(repo_name)
    issue = repo.get_issue(number=issue_number)

    comments = [{
        "id":         c.id,
        "author":     c.user.login if c.user else "unknown",
        "body":       (c.body or "")[:MAX_COMMENT_CHARS],
        "created_at": c.created_at.isoformat(),
        "url":        c.html_url,
    } for c in issue.get_comments()]

    return json.dumps({
        "repo":             repo_name,
        "number":           issue.number,
        "title":            issue.title,
        "state":            issue.state,
        "body":             (issue.body or "")[:MAX_BODY_CHARS],
        "labels":           [lb.name for lb in issue.labels],
        "assignees":        [a.login for a in issue.assignees],
        "author":           issue.user.login if issue.user else "unknown",
        "created_at":       issue.created_at.isoformat(),
        "updated_at":       issue.updated_at.isoformat(),
        "url":              issue.html_url,
        "comment_count":    len(comments),
        "comments_omitted": max(0, len(comments) - MAX_COMMENTS),
        "comments":         comments[-MAX_COMMENTS:],
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def list_repo_files(repo_name: str, path: str = "", ref: str = "", recursive: bool = False) -> str:
    """
    List files and directories in a GitHub repository.

    Args:
        repo_name: Full repo, e.g. 'owner/repo'
        path:      Directory path (empty = repo root)
        ref:       Branch or commit SHA (empty = default branch)
        recursive: True lists every file under 'path' in one call (capped at 500
                   entries). Use it once to map the repo instead of walking folders.

    Returns:
        JSON with repo info and file listing with types and sizes.
    """
    repo = _repo(repo_name)
    path, branch = _check_path(path), _check_ref(ref) or repo.default_branch
    truncated = False

    if recursive:
        tree = repo.get_git_tree(branch, recursive=True)
        prefix = path.strip("/") + "/" if path.strip("/") else ""
        files = [
            {"path": e.path, "type": "dir" if e.type == "tree" else "file", "size_bytes": e.size or 0}
            for e in tree.tree if e.path.startswith(prefix)
        ]
        truncated = bool(tree.truncated) or len(files) > MAX_TREE_ENTRIES
        files = files[:MAX_TREE_ENTRIES]
    else:
        contents = repo.get_contents(path, ref=branch)
        if not isinstance(contents, list):
            contents = [contents]
        files = sorted(
            [{"path": f.path, "name": f.name, "type": f.type, "size_bytes": f.size} for f in contents],
            key=lambda x: (x["type"] != "dir", x["name"]),
        )

    return json.dumps({
        "repo":       repo_name,
        "branch":     branch,
        "path":       path or "/",
        "item_count": len(files),
        "truncated":  truncated,
        "contents":   files,
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def get_file_content(repo_name: str, file_path: str, ref: str = "", start_line: int = 1) -> str:
    """
    Read a file from a GitHub repository, one page at a time, with line numbers.

    Args:
        repo_name:  Full repo, e.g. 'owner/repo'
        file_path:  File path, e.g. 'src/utils.py'
        ref:        Branch or commit SHA (empty = default branch)
        start_line: First line to return (default 1). A page holds up to 400 lines.
                    When the result has 'next_start_line', call again with that
                    value to read further.

    Returns:
        JSON with file metadata and 'content', each line prefixed 'N: '.
    """
    repo = _repo(repo_name)
    branch = _check_ref(ref) or repo.default_branch
    file_obj, raw, err = _read_text(repo, _check_path(file_path), branch)
    if err:
        return err

    lines = raw.splitlines()
    start = max(1, start_line)
    page, chars = [], 0
    for n, line in enumerate(lines[start - 1:start - 1 + MAX_LINES], start):
        numbered = f"{n}: {line}"
        if page and chars + len(numbered) > MAX_PAGE_CHARS:
            break
        page.append(numbered[:MAX_PAGE_CHARS])  # a single minified line can exceed the page
        chars += len(numbered)
    end = start + len(page) - 1

    return json.dumps({
        "repo":            repo_name,
        "branch":          branch,
        "path":            file_path,
        "size_bytes":      file_obj.size,
        "total_lines":     len(lines),
        "start_line":      start,
        "end_line":        end,
        "next_start_line": end + 1 if end < len(lines) else None,
        "content":         "\n".join(page),
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def search_code(repo_name: str, query: str, max_results: int = 10) -> str:
    """
    Search the repository's code for a symbol, error message or keyword.
    Use this to locate where something is defined or used before reading files.
    Only the default branch is indexed.

    Args:
        repo_name:   Full repo, e.g. 'owner/repo'
        query:       Text to search for, e.g. 'def parse_header' or an exact
                     error message. GitHub qualifiers such as 'language:python'
                     or 'path:src' are allowed (they are ignored when the
                     server searches a local checkout).
        max_results: Max matching files to return (default: 10, max: 20)

    Returns:
        JSON with matching file paths and the code fragments that matched.
    """
    max_results = max(1, min(max_results, 20))
    _check_repo(repo_name)
    if LOCAL_REPO_PATH and repo_name.lower() == LOCAL_REPO_NAME.lower():
        try:
            return _local_search(repo_name, query, max_results)
        except (OSError, subprocess.SubprocessError):
            log.warning("local search failed; using GitHub code search", exc_info=True)
    results = _github().search_code(f"{_scoped(query)} repo:{repo_name}", highlight=True)

    matches = []
    for item in _in_repo(results, repo_name, max_results):
        matches.append({
            "path":      item.path,
            "url":       item.html_url,
            "fragments": [m.get("fragment", "") for m in (item.text_matches or [])],
        })

    return json.dumps({
        "repo":        repo_name,
        "query":       query,
        "total_found": results.totalCount,
        "matches":     matches,
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def search_issues(repo_name: str, query: str, max_results: int = 10) -> str:
    """
    Search a repository's issues and pull requests with GitHub search syntax.
    Use it to find duplicates, to check whether someone is already working on
    an issue, and to build a triage queue.

    Args:
        repo_name:   Full repo, e.g. 'owner/repo'
        query:       GitHub issue search query. It must contain 'is:issue' or 'is:pr'.
                     Examples:
                       is:issue crash on empty header             possible duplicates, any state
                       is:pr is:open 1234                         open pull requests mentioning issue 1234
                       is:issue is:open no:assignee comments:0    issues nobody has answered
                       is:issue is:open no:label                  unlabelled issues
                       is:issue is:open no:assignee label:"good first issue"
                       is:issue is:open updated:<2026-10-01       stale issues
                       is:pr is:open review:none                  pull requests waiting for review
        max_results: Max results to return (default: 10, max: 30)

    Returns:
        JSON with the total number of matches and the first results.
    """
    max_results = max(1, min(max_results, 30))
    results = _github().search_issues(f"repo:{_check_repo(repo_name)} {_scoped(query)}")

    items = []
    for i in _in_repo(results, repo_name, max_results):
        items.append({
            "number":     i.number,
            "type":       "pull_request" if _is_pr(i) else "issue",
            "title":      i.title,
            "state":      i.state,
            "labels":     [lb.name for lb in i.labels],
            "assignees":  [a.login for a in i.assignees],
            "comments":   i.comments,
            "created_at": i.created_at.isoformat(),
            "updated_at": i.updated_at.isoformat(),
            "author":     i.user.login if i.user else "unknown",
            "url":        i.html_url,
        })

    return json.dumps({
        "repo":        repo_name,
        "query":       query,
        "total_found": results.totalCount,
        "results":     items,
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def find_similar_issues(repo_name: str, issue_number: int, max_results: int = 8) -> str:
    """
    Find issues that may be duplicates of, or related to, a given issue.
    Searches open and closed issues for the title's words, for the
    identifiers and version numbers the report mentions, and for what was
    filed in the six months before it, then ranks the results by how much
    wording they share.

    These are candidates, not verdicts. Before calling anything a duplicate,
    read the closest ones with get_issue_details and compare the actual cause.

    Args:
        repo_name:    Full repo, e.g. 'owner/repo'
        issue_number: The issue to find matches for
        max_results:  Max candidates to return (default: 8, max: 15)

    Returns:
        JSON with candidates, best first, each with a similarity score from
        0 (nothing in common) to 1.
    """
    # ponytail: keyword search plus word overlap finds duplicates that share
    # wording, not ones that describe the same fault differently. Add
    # embeddings (cached vectors, cosine similarity) when that matters; the
    # eval in ../eval measures it.
    max_results = max(1, min(max_results, 15))
    issue = _repo(repo_name).get_issue(number=issue_number)
    body = (issue.body or "")[:1500]
    # Parentheses keep the repo: and is:issue qualifiers applied to every alternative.
    any_of = lambda terms: "(" + " OR ".join(f'"{t}"' for t in terms) + ")" if terms else ""
    since = (issue.created_at - timedelta(days=DUPLICATE_WINDOW_DAYS)).strftime("%Y-%m-%d")
    until = issue.created_at.strftime("%Y-%m-%d")

    queries = [
        any_of(_tokens(issue.title)[:5]),                              # any word of the title; GitHub ranks fuller matches first
        any_of(_symbols(f"{issue.title}\n{body}")[:5]),                # any identifier or version number it mentions
        f"created:{since}..{until} sort:created-desc",                 # filed in the months before: same release, same fault
    ]

    found: dict[int, dict] = {}
    for query in [q for q in queries if q.strip()]:
        for hit in _in_repo(_github().search_issues(f"repo:{repo_name} is:issue {query}"), repo_name, 60):
            if hit.number == issue_number:
                continue
            entry = found.setdefault(hit.number, {
                "number":       hit.number,
                "title":        hit.title,
                "state":        hit.state,
                "state_reason": hit.state_reason,
                "url":          hit.html_url,
                "created_at":   hit.created_at.isoformat(),
                "score":        _similarity(issue.title, body, hit.title, (hit.body or "")[:1500]),
                "matched_queries": 0,
            })
            entry["matched_queries"] += 1

    ranked = sorted(found.values(), key=lambda e: -(e["score"] + 0.05 * e["matched_queries"]))[:max_results]
    for entry in ranked:
        entry["score"] = round(entry["score"], 2)

    return json.dumps({
        "repo":       repo_name,
        "issue":      issue_number,
        "title":      issue.title,
        "searched":   queries,
        "candidates": ranked,
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def check_issue_availability(repo_name: str, issue_number: int) -> str:
    """
    Check whether an issue is free for someone to start on: assignees, open
    pull requests that reference it, and "can I work on this?" comments.

    Args:
        repo_name:    Full repo, e.g. 'owner/repo'
        issue_number: Issue to check

    Returns:
        JSON with 'available' (true/false) and the reasons.
    """
    issue = _repo(repo_name).get_issue(number=issue_number)
    return json.dumps({
        "repo":   repo_name,
        "number": issue.number,
        "title":  issue.title,
        "state":  issue.state,
        "labels": [lb.name for lb in issue.labels],
        "url":    issue.html_url,
        **_claim_status(issue),
    }, indent=2)


@mcp.tool()
@_handle_github_errors
def get_contribution_rules(repo_name: str) -> str:
    """
    Read a repository's contribution rules in one call: CONTRIBUTING, the pull
    request template, and any AI policy. Call this before proposing a change
    to a project the user does not maintain.

    Args:
        repo_name: Full repo, e.g. 'owner/repo'

    Returns:
        JSON with up to 4 rules files (each truncated at 6000 chars) and
        'ai_policy_lines': up to 25 lines from them that mention AI tools. An
        empty list means no AI policy was spotted in these files, not that the
        project has none: read the files before concluding.
    """
    repo = _repo(repo_name)
    tree = repo.get_git_tree(repo.default_branch, recursive=True)
    paths = sorted(
        (e.path for e in tree.tree if e.type == "blob" and e.path.count("/") <= 2 and _RULE_FILES.search(e.path)),
        key=lambda path: (path.count("/"), path.lower()),
    )[:MAX_RULE_FILES]

    files, ai_lines = [], []
    for path in paths:
        _, text, err = _read_text(repo, path, repo.default_branch)
        if err:
            continue
        files.append({"path": path, "truncated": len(text) > MAX_RULE_CHARS, "content": text[:MAX_RULE_CHARS]})
        ai_lines += [f"{path}: {line.strip()}" for line in text.splitlines() if _AI_WORDS.search(line)]

    return json.dumps({
        "repo":            repo_name,
        "files_found":     paths,
        "ai_policy_lines": ai_lines[:25],
        "files":           files,
    }, indent=2)


def _queue(repo_name: str, stale_days: int = 90, per_group: int = 10) -> dict:
    """The maintainer queue as data. No model is involved."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=stale_days)).strftime("%Y-%m-%d")
    # Newest first: a fresh report or pull request is where a quick reply pays
    # off. The totals show the size of the backlog behind them.
    not_queue = f"-label:{QUEUE_LABEL}"   # the queue issue itself is not work
    searches = {
        "unanswered":    f"is:issue is:open no:assignee comments:0 {not_queue} sort:created-desc",
        "prs_waiting":   "is:pr is:open review:none draft:false sort:created-desc",
        "unlabelled":    "is:issue is:open no:label sort:created-desc",
        "stale":         f"is:issue is:open updated:<{cutoff} {not_queue} sort:updated-asc",
    }
    _check_repo(repo_name)
    groups, totals = {}, {}
    for name, query in searches.items():
        results = _github().search_issues(f"repo:{repo_name} {query}")
        groups[name] = [{
            "number":      i.number,
            "title":       i.title,
            "url":         i.html_url,
            "author":      i.user.login if i.user else "unknown",
            "first_timer": i.author_association in ("FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "NONE"),
            "age_days":    _days_since(i.created_at),
            "quiet_days":  _days_since(i.updated_at),
        } for i in _in_repo(results, repo_name, per_group)]
        totals[name] = results.totalCount   # read after iterating: asking first costs another request

    starters = []
    starter_query = f'repo:{repo_name} is:issue is:open label:"good first issue" sort:updated-desc'
    for i in _in_repo(_github().search_issues(starter_query), repo_name, per_group):
        starters.append({"number": i.number, "title": i.title, "url": i.html_url, **_claim_status(i)})

    # ponytail: fixed rules pick the top three. Let a model rank them if
    # maintainers find the picks off.
    urgent = re.compile(r"secur|vulnerab|CVE-|data loss|corrupt|crash|segfault|regression", re.I)
    recent = lambda items: [i for i in items if i["age_days"] <= RECENT_DAYS]
    picks = []
    for item in recent(groups["unanswered"]):
        if urgent.search(item["title"]):
            picks.append({**item, "why": "Looks urgent and has no reply yet"})
    # Among recent newcomers, whoever has waited longest goes first.
    for item in reversed(recent(groups["prs_waiting"])):
        if item["first_timer"]:
            picks.append({**item, "why": f"First-time contributor has waited {item['age_days']} days for a first review"})
    for item in groups["unanswered"][:2] + groups["prs_waiting"][:2]:
        picks.append({**item, "why": f"No response yet ({item['age_days']} days)"})
    top_three, seen = [], set()
    for pick in picks:
        if pick["number"] not in seen and len(top_three) < 3:
            seen.add(pick["number"])
            top_three.append(pick)

    return {
        "repo":           repo_name,
        "generated_at":   datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "top_three":      top_three,
        "totals":         totals,
        "starter_issues": starters,
        **groups,
    }


@mcp.tool()
@_handle_github_errors
def maintainer_queue(repo_name: str, stale_days: int = 90) -> str:
    """
    What needs a maintainer's attention, in one call: the three most pressing
    items, issues nobody has answered, pull requests waiting for review,
    unlabelled issues, stale issues, and who has claimed each starter issue.

    Args:
        repo_name:  Full repo, e.g. 'owner/repo'
        stale_days: Days without activity before an issue counts as stale (default 90)

    Returns:
        JSON with 'top_three', the four groups (newest first, with totals; the
        stale group is longest-quiet first) and 'starter_issues' with
        assignees, open pull requests and claims.
    """
    return json.dumps(_queue(repo_name, max(1, stale_days)), indent=2)


def queue_markdown(repo_name: str, stale_days: int = 90) -> str:
    """The queue as a Markdown report, for the scheduled GitHub Action."""
    q = _queue(repo_name, stale_days)
    # Titles are written by anyone. As code spans they cannot mention people,
    # link out or load an image from the maintainers' own queue.
    safe = lambda i: "`" + i["title"].replace("`", "'") + "`"
    line = lambda i, extra="": f"- #{i['number']} {safe(i)}{extra}"
    out = [f"_Updated {q['generated_at']}. Generated from GitHub search, with no AI involved._", ""]

    out.append("## Today: the three that matter most")
    out += [f"{n}. #{i['number']} {safe(i)} — {i['why']}" for n, i in enumerate(q["top_three"], 1)] or ["Nothing is waiting."]

    sections = [
        ("prs_waiting", "Pull requests waiting for a first review", lambda i: f" — {i['age_days']} days" + (", first-time contributor" if i["first_timer"] else "")),
        ("unanswered",  "Issues nobody has answered",               lambda i: f" — {i['age_days']} days"),
        ("unlabelled",  "Unlabelled issues",                        lambda i: f" — {i['age_days']} days"),
        ("stale",       f"Quiet for {stale_days}+ days",            lambda i: f" — {i['quiet_days']} days quiet"),
    ]
    for key, title, extra in sections:
        shown, total = q[key], q["totals"][key]
        out += ["", f"## {title} ({total})"]
        out += [line(i, extra(i)) for i in shown] or ["None."]
        if total > len(shown):
            out.append(f"- …and {total - len(shown)} more")

    out += ["", "## Starter issues: who is on them"]
    for i in q["starter_issues"]:
        if i["assignees"]:
            status = "assigned to " + ", ".join(i["assignees"])
        elif i["open_pull_requests"]:
            status = "open pull request " + ", ".join(f"#{n}" for n in i["open_pull_requests"])
        elif i["claims"]:
            newest = min(c["days_ago"] for c in i["claims"])
            status = f"{len(i['claims'])} claim(s), newest {newest} days ago" + ("" if newest <= CLAIM_FRESH_DAYS else " — free again")
        else:
            status = "free"
        out.append(line(i, f" — {status}"))
    if not q["starter_issues"]:
        out.append("None labelled `good first issue`.")
    return "\n".join(out) + "\n"


@_handle_github_errors
def add_labels(repo_name: str, issue_number: int, labels: list[str]) -> str:
    """
    Add labels to an issue. Only labels that already exist in the repository
    are applied; this never creates a label.

    Args:
        repo_name:    Full repo, e.g. 'owner/repo'
        issue_number: Issue to label
        labels:       Label names to add

    Returns:
        JSON with the labels applied, the names that do not exist, and the
        repository's available labels.
    """
    repo = _repo(repo_name)
    existing = {lb.name.lower(): lb.name for lb in repo.get_labels()}
    applied = [existing[name.lower()] for name in labels if name.lower() in existing]
    if applied:
        repo.get_issue(number=issue_number).add_to_labels(*applied)
        log.info("WRITE add_labels repo=%s issue=%s labels=%s", repo_name, issue_number, applied)

    return json.dumps({
        "success":          bool(applied),
        "applied":          applied,
        "unknown_labels":   [name for name in labels if name.lower() not in existing],
        "available_labels": sorted(existing.values()),
    }, indent=2)


@_handle_github_errors
def post_fix_comment(repo_name: str, issue_number: int, fix_suggestion: str) -> str:
    """
    Post a formatted AI-generated bug fix as a comment on a GitHub issue.

    Args:
        repo_name:      Full repo, e.g. 'owner/repo'
        issue_number:   Issue number to comment on
        fix_suggestion: The full fix analysis text (markdown)

    Returns:
        JSON confirmation with comment URL and timestamp.
    """
    repo = _repo(repo_name)
    issue = repo.get_issue(number=issue_number)

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    comment_body = f"""> [!NOTE]
> AI-generated analysis, posted after a person approved it. It has not been tested and can be wrong: check it against the code before acting on it.

{fix_suggestion.strip()}
"""
    comment = issue.create_comment(comment_body)
    log.info("WRITE post_fix_comment repo=%s issue=%s url=%s", repo_name, issue_number, comment.html_url)

    return json.dumps({
        "success":     True,
        "comment_id":  comment.id,
        "comment_url": comment.html_url,
        "issue_url":   issue.html_url,
        "posted_at":   timestamp,
    }, indent=2)


@_handle_github_errors
def create_fix_pr(repo_name: str, issue_number: int, file_path: str,
                  old_code: str, new_code: str, explanation: str) -> str:
    """
    Apply a fix to one file and open a DRAFT pull request that closes the issue
    (a normal pull request where the repository's plan has no drafts).
    Refuses issues labelled 'good first issue' and files under .github/.
    Replaces 'old_code' with 'new_code' on the branch 'bugfix/issue-<number>'.
    For a fix that spans several files, call once per file: later calls add
    commits to the same branch and pull request.

    Args:
        repo_name:    Full repo, e.g. 'owner/repo'
        issue_number: Issue the fix resolves
        file_path:    File to change, e.g. 'src/utils.py'
        old_code:     Exact code to replace, copied from get_file_content
                      WITHOUT the 'N: ' line-number prefixes. Must occur
                      exactly once in the file.
        new_code:     Replacement code
        explanation:  Root cause and why the fix works (markdown, PR body)

    Returns:
        JSON with the pull request URL, branch and commit SHA.
    """
    # ponytail: commits straight to the target repo, so the token needs push
    # access. Add a fork-and-PR flow if fixes for third-party repos are needed.
    repo = _repo(repo_name)
    file_path = _check_path(file_path)
    if file_path.lower().startswith(".github/"):
        return _error(
            "POLICY_BLOCKED",
            "This tool does not change files under .github/: a pushed workflow runs with the repository's secrets.",
            "Describe the change so a maintainer can make it by hand.",
        )
    issue = repo.get_issue(number=issue_number)
    if any(_STARTER_LABEL.search(lb.name) for lb in issue.labels):
        return _error(
            "POLICY_BLOCKED",
            "This issue is labelled as a starter issue, which projects keep for new contributors.",
            "Do not open an AI-generated pull request for it. Explain the fix to the user instead.",
        )
    base = repo.default_branch
    branch = f"bugfix/issue-{issue_number}"

    try:
        repo.get_git_ref(f"heads/{branch}")
        branch_exists = True
    except UnknownObjectException:
        branch_exists = False
    open_prs = list(repo.get_pulls(state="open", head=f"{repo.owner.login}:{branch}")) if branch_exists else []
    if branch_exists and not open_prs:
        return _error(
            "BRANCH_EXISTS",
            f"The branch '{branch}' is left over from an earlier attempt and has no open pull request.",
            "Ask a maintainer to delete that branch on GitHub, then try again.",
        )

    # Check the change against the code it will land on before creating anything.
    file_obj, text, err = _read_text(repo, file_path, branch if branch_exists else base)
    if err:
        return err

    # A file that uses CRLF throughout is matched with LF and written back as CRLF.
    crlf = "\r\n" in text and "\n" not in text.replace("\r\n", "")
    norm = (lambda t: t.replace("\r\n", "\n")) if crlf else (lambda t: t)
    text, old_code, new_code = norm(text), norm(old_code), norm(new_code)
    count = text.count(old_code) if old_code else 0
    if count != 1:
        return _error(
            "SNIPPET_NOT_UNIQUE" if count else "SNIPPET_NOT_FOUND",
            f"old_code occurs {count} times in '{file_path}'; it must occur exactly once.",
            "Re-read the file with get_file_content and copy the exact lines, "
            "without the 'N: ' prefixes. Include more surrounding lines if it is ambiguous.",
        )
    new_text = text.replace(old_code, new_code)
    if crlf:
        new_text = new_text.replace("\n", "\r\n")

    if not branch_exists:
        repo.create_git_ref(f"refs/heads/{branch}", repo.get_branch(base).commit.sha)
    commit = repo.update_file(
        file_path, f"Fix #{issue_number}: update {file_path}", new_text, file_obj.sha, branch=branch
    )["commit"]

    if open_prs:
        pr = open_prs[0]
    else:
        details = dict(
            title=f"Fix #{issue_number}: {issue.title}",
            body=(
                f"Fixes #{issue_number}\n\n{explanation.strip()}\n\n---\n"
                "AI-Generated: yes. This pull request was written by an AI agent and has not been "
                "tested. **Review it and run the tests before marking it ready.**"
            ),
            head=branch,
            base=base,
        )
        try:
            pr = repo.create_pull(draft=True, **details)
        except GithubException as e:
            # Some plans have no draft pull requests. Only then, open a normal one.
            if e.status != 422 or "draft" not in json.dumps(e.data).lower():
                raise
            pr = repo.create_pull(**details)

    log.info("WRITE create_fix_pr repo=%s issue=%s file=%s pr=%s commit=%s",
             repo_name, issue_number, file_path, pr.html_url, commit.sha)
    return json.dumps({
        "success":    True,
        "pr_number":  pr.number,
        "pr_url":     pr.html_url,
        "branch":     branch,
        "commit_sha": commit.sha,
        "file":       file_path,
    }, indent=2)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    return JSONResponse({"status": "ok", "writes_enabled": ALLOW_WRITES})


if ALLOW_WRITES:
    mcp.tool()(add_labels)
    mcp.tool()(post_fix_comment)
    mcp.tool()(create_fix_pr)


if __name__ == "__main__":
    if os.getenv("MCP_TRANSPORT") == "stdio":
        # Launched as a subprocess by Claude Code, Codex, Antigravity, Cursor, etc.
        mcp.run()
    else:
        # Only answer requests addressed to a name we serve. Otherwise a web page
        # open in the operator's browser could reach a server on localhost by
        # DNS rebinding, and this server has no login. Cloud Run (K_SERVICE) is
        # excluded: it is private, behind Google's front end and IAM.
        # ALLOWED_HOSTS adds names (for example a Kubernetes service name) to the built-in ones.
        names = ["localhost", "127.0.0.1", "[::1]", "mcp_server"] + os.getenv("ALLOWED_HOSTS", "").split(",")
        hosts = [entry for name in names if name.strip() for entry in (name.strip(), name.strip() + ":*")]
        security = None if os.getenv("K_SERVICE") else TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts)
        # Stateless JSON responses: any instance can serve any request.
        mcp.run(
            transport="streamable-http",
            host="0.0.0.0",
            port=int(os.getenv("PORT", "8080")),
            stateless_http=True,
            json_response=True,
            transport_security=security,
        )
