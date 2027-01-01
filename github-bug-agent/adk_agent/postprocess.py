"""Turn a model's answer into something safe to post as a GitHub comment.

    python postprocess.py ANSWER.md COMMENT.md [PATH_TO_REPO_CHECKOUT]

The answer was written by a model that read text from strangers (the issue),
so treat it as untrusted: no images, no outside links, no notifications.
"""
import re
import subprocess
import sys

MAX_CHARS = 6000
_CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.S)   # fenced blocks and inline code are left alone
_PATH = re.compile(r"`([\w./-]+\.[A-Za-z0-9]{1,5})(?::\d+(?:-\d+)?)?`")


def _clean_prose(text: str) -> str:
    # Images load automatically, so an injected URL can carry data out.
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[image removed]", text)
    # Links keep their text; only github.com targets stay clickable.
    text = re.sub(r"\[([^\]]+)\]\((?!https://github\.com/)[^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]*>", "", text)                                   # raw HTML, including <img>
    text = re.sub(r"(?<![\w(`])(https?://(?!github\.com/)[^\s)>\]]+)", r"`\1`", text)
    # A mention notifies that person; in backticks it does not.
    return re.sub(r"(?<![\w`/])@([A-Za-z0-9][A-Za-z0-9-]*)", r"`@\1`", text)


def sanitize(text: str) -> str:
    parts = _CODE.split(text)
    text = "".join(part if i % 2 else _clean_prose(part) for i, part in enumerate(parts))
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0]
        if text.count("```") % 2:
            text += "\n```"
        text += "\n\n_(shortened)_"
    return text.strip()


def missing_paths(text: str, repo_path: str) -> list[str]:
    """File paths the answer cites that are not in the repository."""
    listed = subprocess.run(["git", "-C", repo_path, "ls-files"], capture_output=True,
                            text=True, encoding="utf-8", errors="replace").stdout.splitlines()
    if not listed:
        return []
    cited = dict.fromkeys(p.removeprefix("./") for p in _PATH.findall(text))
    return [p for p in cited if p not in listed and not any(f.endswith("/" + p) for f in listed)]


def as_comment(answer: str, missing: list[str]) -> str:
    out = ["> [!NOTE]",
           "> AI-generated analysis, requested by a maintainer. It can be wrong: "
           "check it against the code before acting on it."]
    if missing:
        out += [">", "> **It cites files that do not exist in this repository:** "
                + ", ".join(f"`{p}`" for p in missing) + ". Treat it with extra caution."]
    out += ["", "<details>", "<summary>Show the analysis</summary>", "", sanitize(answer), "", "</details>"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as f:
        answer = f.read()
    missing = missing_paths(answer, sys.argv[3]) if len(sys.argv) == 4 else []
    with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as f:
        f.write(as_comment(answer, missing))
