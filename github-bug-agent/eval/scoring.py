"""Scoring for the evaluation harness. Pure functions, no I/O."""
import re

# ponytail: a bare name such as `models.py` counts as a path only with one of
# these extensions (so `requests.get` does not). A token with a "/" is accepted
# with any extension. Names like "Node.js" still slip through; extend if it matters.
_KNOWN_EXT = frozenset(
    "py pyi pyx js jsx mjs cjs ts tsx go rs java kt c h cc cpp hpp cs rb php swift scala sh "
    "md rst txt json yaml yml toml cfg ini html css scss vue sql xml lock".split()
)
_NOT_FIX_DIRS = frozenset(
    "test tests testing __tests__ spec specs e2e fixtures testdata doc docs documentation "
    "changelog changelog.d newsfragments .changeset releasenotes "
    ".github .circleci .gitlab .buildkite .azure-pipelines".split()
)
_NOT_FIX_NAMES = frozenset(
    "conftest.py tox.ini noxfile.py package-lock.json npm-shrinkwrap.json pnpm-lock.yaml go.sum "
    ".gitlab-ci.yml .travis.yml azure-pipelines.yml appveyor.yml jenkinsfile "
    ".pre-commit-config.yaml codecov.yml".split()
)
_NOT_FIX_NAME = re.compile(
    r"^tests?[._]|_tests?\.|\.(test|spec)\.|\.(md|mdx|rst|adoc|lock)$"
    r"|^(changelog|changes|history|news|release[-_]?notes)(\.txt)?$"
)
_CAMEL_TEST = re.compile(r"[a-z0-9]Tests?\.\w+$")  # FooTest.java, but not latest.py
_LABELS_LINE = re.compile(r"^[\s*`>#-]*LABELS\s*:(.*)$", re.I | re.M)


def extract_paths(answer: str) -> set[str]:
    """File paths an answer mentions, without `:line` / `#L..` suffixes or a leading `./`."""
    paths = set()
    # ":" and "#" are not token characters, so line suffixes fall away here.
    for token in re.findall(r"[\w.@+/-]+", answer or ""):
        token = re.sub(r"^(\./)+|^/+", "", token.rstrip("./"))
        stem, dot, ext = token.rsplit("/", 1)[-1].rpartition(".")
        if stem and ext[:1].isalpha() and ext.isalnum() and ("/" in token or ext.lower() in _KNOWN_EXT):
            paths.add(token)
    return paths


def _same_file(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def file_recall_precision(named: set[str], truth: set[str]) -> tuple[float, float]:
    """(share of truth files that were named, share of named files that are truth files)."""
    if not named or not truth:
        return 0.0, 0.0
    found = sum(any(_same_file(n, t) for n in named) for t in truth)
    right = sum(any(_same_file(n, t) for t in truth) for n in named)
    return found / len(truth), right / len(named)


def label_f1(predicted, actual) -> float:
    p = {label.strip().lower() for label in predicted if label.strip()}
    a = {label.strip().lower() for label in actual if label.strip()}
    both = len(p & a)
    return 2 * both / (len(p) + len(a)) if both else 0.0


def parse_labels(answer: str) -> list[str]:
    """Labels from the last `LABELS: a, b, c` line of an answer ([] if there is none)."""
    lines = _LABELS_LINE.findall(answer or "")
    if not lines:
        return []
    return [label for label in (part.strip(" \t\r*`'\"") for part in lines[-1].split(",")) if label]


def is_fix_file(path: str) -> bool:
    """False for tests, docs, changelogs, lock files and CI config."""
    parts = path.lower().split("/")
    if _NOT_FIX_DIRS.intersection(parts[:-1]) or parts[-1] in _NOT_FIX_NAMES:
        return False
    return not (_NOT_FIX_NAME.search(parts[-1]) or _CAMEL_TEST.search(path))
