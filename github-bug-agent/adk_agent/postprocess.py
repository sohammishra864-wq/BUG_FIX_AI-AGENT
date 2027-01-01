"""Turn a model's answer into something safe to post as a GitHub comment.

    python postprocess.py ANSWER.md COMMENT.md [PATH_TO_REPO_CHECKOUT] [OWNER/REPO]

The answer was written by a model that read text from strangers (the issue),
so treat it as hostile: it must not load images, link anywhere but this
repository, notify people, or emit HTML.

How: nothing is removed and nothing is parsed as Markdown, because any
difference between our idea of Markdown and GitHub's is a way through.
Instead an invisible zero-width space is inserted wherever a live construct
could start, which stops GitHub from recognising it. Only fenced code blocks
that start in the first column are left untouched; GitHub renders those
literally.
"""
import re
import subprocess
import sys

MAX_CHARS = 6000
ZW = "\u200b"   # zero-width space

_FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})(.*)$")
_DEFINITION = re.compile(r"^( {0,3})\[(?=[^\]]*\]:)")            # "[name]: url" would give reference links a target
_TAG = re.compile(r"<(?=[A-Za-z/!?])")                           # HTML tags, comments and <https://...> autolinks
_SCHEME = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*(?=://)|mailto(?=:)|xmpp(?=:))")   # bare URLs GitHub would turn into links
_WWW = re.compile(r"(?i)\bwww(?=\.)")
_MENTION = re.compile(r"(?<![A-Za-z0-9])@(?=[A-Za-z0-9])")       # not the @ inside an email address
_CROSS_REF = re.compile(r"(?<=[\w.-])/(?=[\w.-]+#\d)")           # owner/repo#12 notifies another repository

# File paths an answer cites, such as `src/app.py:10`. A bare name like
# `response.json` or `Node.js` is as likely to be code as a file, so only
# paths with a folder are checked.
_PATH = re.compile(r"`((?:[\w.-]+/)+[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,4})(?::\d+(?:-\d+)?)?`")


def _defuse(line: str, allowed_link: str) -> str:
    """One line of prose with every live construct switched off."""
    line = _DEFINITION.sub(lambda m: m.group(1) + "\\[", line)
    line = _TAG.sub("<" + ZW, line)
    keep = []   # links into this repository stay live: hide them from the next steps

    def stash(match):
        keep.append(match.group(0))
        return f"\x00{len(keep) - 1}\x00"

    line = line.replace("\x00", "")
    line = re.sub(r"\]\(" + re.escape(allowed_link) + r"[^\s()<>]*\)", stash, line)
    line = re.sub(re.escape(allowed_link) + r"[^\s()<>\]]*", stash, line)
    line = line.replace("](", "]" + ZW + "(")                    # no other link or image gets a target
    line = _SCHEME.sub(lambda m: m.group(1) + ZW, line)
    line = _WWW.sub("www" + ZW, line)
    line = _CROSS_REF.sub("/" + ZW, line)
    line = _MENTION.sub("@" + ZW, line)
    return re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], line)


def sanitize(text: str, repo: str = "") -> str:
    """`repo` ("owner/name") limits live links to that repository; without it,
    links to anywhere on github.com stay live."""
    allowed_link = f"https://github.com/{repo}/" if repo else "https://github.com/"
    text = text.replace("\r\n", "\n").replace(ZW, "")[:MAX_CHARS * 4]
    out, fence = [], ""
    for line in text.split("\n"):
        if fence:
            out.append(line)
            # Close as eagerly as GitHub does, so nothing after the block is mistaken for code.
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*", line):
                fence = ""
            continue
        opener = _FENCE_OPEN.match(line)
        # A backtick fence may not have a backtick in its info string.
        if opener and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
            fence = opener.group(1)
            out.append(line)
        else:
            out.append(_defuse(line, allowed_link))
    if fence:
        out.append(fence)

    text = "\n".join(out).strip()
    if len(text) > MAX_CHARS:
        kept, fence = [], ""
        for line in text.split("\n"):
            if sum(len(k) + 1 for k in kept) + len(line) > MAX_CHARS:
                break
            kept.append(line)
            opener = _FENCE_OPEN.match(line)
            if fence and re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*", line):
                fence = ""
            elif not fence and opener and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
                fence = opener.group(1)
        text = "\n".join(kept + ([fence] if fence else [])) + "\n\n_(shortened)_"
    return text


def missing_paths(text: str, repo_path: str) -> list[str]:
    """File paths the answer cites that are not in the repository."""
    listed = subprocess.run(["git", "-c", "core.quotePath=false", "-C", repo_path, "ls-files"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.splitlines()
    if not listed:
        return []
    cited = dict.fromkeys(p.removeprefix("./") for p in _PATH.findall(text))
    return [p for p in cited if p not in listed and not any(f.endswith("/" + p) for f in listed)]


def as_comment(answer: str, missing: list[str], repo: str = "") -> str:
    out = ["> [!NOTE]",
           "> AI-generated analysis, requested by a maintainer. It can be wrong: "
           "check it against the code before acting on it."]
    if missing:
        out += [">", "> **It cites files that do not exist in this repository:** "
                + ", ".join(f"`{p}`" for p in missing) + ". Treat it with extra caution."]
    out += ["", "<details>", "<summary>Show the analysis</summary>", "", sanitize(answer, repo), "", "</details>"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4, 5):
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as f:
        answer = f.read()
    missing = missing_paths(answer, sys.argv[3]) if len(sys.argv) >= 4 else []
    with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as f:
        f.write(as_comment(answer, missing, sys.argv[4] if len(sys.argv) == 5 else ""))
