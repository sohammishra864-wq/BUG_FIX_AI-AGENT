"""Run: python -m pytest adk_agent"""
import re
import subprocess

import pytest
from markdown_it import MarkdownIt   # test dependency: pip install markdown-it-py

import postprocess
from postprocess import ZW

EVIL = "https://evil.example/x.png?q=SECRET"
_HARMLESS_TAGS = r"p|pre|code|em|strong|h\d|ul|ol|li|blockquote|hr|br"


def live(markdown: str) -> list[str]:
    """What a real Markdown parser makes live in this text: images, links, any
    other HTML, and @-mentions outside code."""
    html = MarkdownIt("commonmark", {"html": True}).render(markdown)
    tags = re.findall(rf"<(?!/?(?:{_HARMLESS_TAGS})\b)[A-Za-z!?/][^>]*>", html)
    prose = re.sub(r"(?s)<code.*?</code>", "", html)
    return tags + re.findall(r"(?<![A-Za-z0-9])@[A-Za-z0-9][\w-]*", prose)


# Every one of these got something live through an earlier version of sanitize().
ATTACKS = [
    f"![x]({EVIL})",
    f"[login]({EVIL})",
    f"![`a`]({EVIL})",
    f"[`x`]({EVIL})",
    f"![a[b]c]({EVIL})",
    f"\\`![x]({EVIL}) @octocat\\`",
    f"\\`@octocat <img src={EVIL}> [click]({EVIL})\\`",
    f"a ``` b\n\n![x]({EVIL})\n\n[login]({EVIL})\n\nc ``` d",
    f"foo ```\n\n</details>\n\n## heading\n\n<img src={EVIL}>\n\nbar ```",
    "![a][b]\n\n[b]: HTTPS://evil.example/x.png",
    f"![x]<b>({EVIL})",
    '<img src="HTTPS://evil.example/x.png" alt="`x`">',
    f"<pre\n```\n<img src={EVIL}>\n```\n>",
    f"<div>\n```\n<img src={EVIL}>\n```\n</div>",
    f"- item\n  ```\n@octocat ![x]({EVIL})\n```",
    f"# title ` @octocat\n` a ` b ![x]({EVIL})",
    f"<{EVIL}>",
    "Thanks `@octocat and /@octocat and _@octocat_",
    f"<a href='{EVIL}'>click</a>",
    "<!-- x --><script>alert(1)</script>",
    f"[x]: {EVIL}\n\n![x]",
    f"[click][x]\n\n   [x]: <{EVIL}>",
]


@pytest.mark.parametrize("attack", ATTACKS)
def test_attack_is_live_before_and_dead_after(attack):
    assert live(attack), "the test input is not an attack"
    assert live(postprocess.sanitize(attack, repo="o/r")) == []


def test_bare_urls_and_cross_repository_references_are_switched_off():
    out = postprocess.sanitize("see https://evil.example/now or www.evil.example, mailto:a@b.co, other/repo#12", repo="o/r")
    assert f"https{ZW}://evil.example/now" in out and f"www{ZW}.evil.example" in out
    assert f"mailto{ZW}:" in out and f"other/{ZW}repo#12" in out


def test_links_into_the_same_repository_stay_live():
    text = ("See [#12](https://github.com/o/r/issues/12) and https://github.com/o/r/pull/3, "
            "but not [x](https://github.com/other/repo/issues/1) or https://github.com@evil.example/")
    out = postprocess.sanitize(text, repo="o/r")
    assert "[#12](https://github.com/o/r/issues/12)" in out and " https://github.com/o/r/pull/3," in out
    assert f"[x]{ZW}(https{ZW}://github.com/other/" in out and f"https{ZW}://github.com@evil" in out
    # Without a repository, any github.com link is kept.
    assert "[x](https://github.com/other/repo/issues/1)" in postprocess.sanitize(text)


def test_ordinary_writing_and_code_are_not_damaged():
    text = (
        "Fails when n < 0 and a > b.\n\n## Fix\n\nReturn early. Cause: the check at `src/app.py:10`.\n\n"
        "> Note: check callers.\n\n"
        "```python\n@property\ndef items(self) -> List<int>:\n    return fetch('https://api.example/v1')  # see [docs](x)\n```\n\n"
        "~~~\n<b>raw</b> @user\n~~~\n\n````\n```\nnested\n```\n````\n"
    )
    assert postprocess.sanitize(text) == text.strip()                 # nothing here is hostile, so nothing changes
    # Inline code keeps its text; only invisible characters are added.
    inline = postprocess.sanitize("Use `Map<String, @Nullable T>` here")
    assert inline.replace(ZW, "") == "Use `Map<String, @Nullable T>` here"


def test_an_unclosed_code_block_is_closed_so_it_cannot_swallow_the_page():
    assert postprocess.sanitize("intro\n```python\nx = 1").endswith("x = 1\n```")


def test_long_answers_are_cut_with_the_code_fence_closed():
    text = "intro\n```python\n" + "x = 1\n" * 2000
    out = postprocess.sanitize(text)
    assert len(out) < postprocess.MAX_CHARS + 50
    assert out.count("```") % 2 == 0 and out.endswith("_(shortened)_")


def test_only_real_paths_that_do_not_exist_are_flagged(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "models.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)

    answer = ("The bug is in `src/models.py:42` and `src/invented.py`. It calls `requests.get`, reads "
              "`response.json` on `v2.32.3` under `Node.js`, e.g. `models.py`.")
    assert postprocess.missing_paths(answer, str(tmp_path)) == ["src/invented.py"]

    comment = postprocess.as_comment(answer, ["src/invented.py"])
    assert comment.startswith("> [!NOTE]\n> AI-generated analysis")
    assert "cites files that do not exist" in comment and "<details>" in comment
