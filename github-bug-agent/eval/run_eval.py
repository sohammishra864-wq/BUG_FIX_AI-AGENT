"""Score the agents against a dataset made by build_dataset.py.

    python run_eval.py data/owner__repo.json [--only duplicates|localization|labels] [--limit N] [-o results.json]

duplicates needs GITHUB_TOKEN. localization and labels also need the MCP server
running (MCP_SERVER_URL) and the model's API key: see ../.env.example.
"""
import argparse
import asyncio
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path
from statistics import mean
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
# mcp_server goes first: adk_agent has its own main.py, and `main` must be the server.
sys.path[:0] = [str(ROOT / "mcp_server"), str(ROOT / "adk_agent")]

import main as server  # noqa: E402
from scoring import extract_paths, file_recall_precision, is_fix_file, label_f1, parse_labels  # noqa: E402

SECTIONS = ("duplicates", "localization", "labels")
SEARCH_PAUSE = 12  # seconds between duplicate cases: each makes up to 6 search requests, GitHub allows 30 a minute

LOCALIZE = """Find the root cause of the bug report below. The repository is {repo}.

Rules for this run:
- Read code only as it was at commit {base_sha}: pass that value as the `ref`
  argument of every `list_repo_files` and `get_file_content` call.
- `search_code` only sees the newest code. Use it to find where things are, then
  read the file at the commit above before drawing conclusions.
- Do not call `get_issue_details`, `search_issues`, `find_similar_issues` or
  `check_issue_availability`. Everything known about the report is below.
- Do not ask questions and do not offer to post anything. Answer once.
- Name every file that has to change, as a full path from the repository root.

Issue title: {title}

{body}
"""

LABEL = """Suggest labels for the issue below, which was filed in {repo}.

Rules for this run:
- Choose only from the repository's labels: {repo_labels}
- Do not call `get_issue_details`, `search_issues` or `list_repo_issues`. The
  full text of the issue is below.
- Do not ask questions and do not offer to apply anything. Answer once.
- End your answer with one line in exactly this form:
LABELS: first label, second label

Issue title: {title}

{body}
"""


def _print_case(section: str, row: dict) -> None:
    scores = " ".join(f"{k}={v}" for k, v in row.items() if isinstance(v, (bool, float)))
    print(f"{section} #{row['issue_number']}: {'ERROR ' + row['error'] if 'error' in row else scores}", flush=True)


def eval_duplicates(repo: str, cases: list[dict], rows: list[dict]) -> None:
    for i, case in enumerate(cases):
        if i:
            time.sleep(SEARCH_PAUSE)
        row = {"issue_number": case["issue_number"], "duplicate_of": case["duplicate_of"]}
        reply = json.loads(server.find_similar_issues(repo, case["issue_number"], 8))
        if reply.get("error"):
            row["error"] = f"{reply.get('code')}: {reply.get('message')}"
        else:
            numbers = [candidate["number"] for candidate in reply["candidates"]]
            row.update(recall_at_8=case["duplicate_of"] in numbers,
                       recall_at_3=case["duplicate_of"] in numbers[:3], candidates=numbers)
        _print_case("duplicates", row)
        rows.append(row)


def score_localization(case: dict, answer: str) -> dict:
    # Tests and docs are left out of fix_files, so they are left out of what the answer named too.
    named = {path for path in extract_paths(answer) if is_fix_file(path)}
    recall, precision = file_recall_precision(named, set(case["fix_files"]))
    return {"recall": round(recall, 3), "precision": round(precision, 3),
            "any_fix_file_named": recall > 0, "named": sorted(named)}


def score_labels(case: dict, answer: str) -> dict:
    predicted = parse_labels(answer)
    return {"f1": round(label_f1(predicted, case["labels"]), 3), "predicted": predicted}


async def eval_model(section: str, agent: str, cases: list[dict], template: str, score, rows: list[dict]) -> None:
    for case in cases:
        row = {"issue_number": case["issue_number"]}
        try:
            import run_once  # adk_agent/run_once.py; needs google-adk, which duplicates can do without
            answer = await run_once.run(agent, template.format(**case))
            if not answer:   # a failed model call, not a wrong answer: keep it out of the means
                raise RuntimeError("the model returned no answer")
            row.update(score(case, answer), answer=answer)
        except Exception as e:  # one failing case, or a missing API key, must not end the run
            row["error"] = f"{type(e).__name__}: {e}"
        _print_case(section, row)
        rows.append(row)


def _mcp_server_down() -> str:
    """Where the MCP server was expected, if nothing answers there. ADK only logs
    that and lets the agent answer without tools, which would score as a real result."""
    url = urlsplit(os.getenv("MCP_SERVER_URL", "http://localhost:8081/mcp"))  # default as in adk_agent/shared.py
    try:
        socket.create_connection((url.hostname, url.port or (443 if url.scheme == "https" else 80)), timeout=5).close()
    except OSError as e:
        return f"{url.geturl()} ({e})"
    return ""


async def run_sections(data: dict, wanted: list[str], limit: int | None, results: dict) -> None:
    # One event loop for every model case, so no MCP connection is reused across loops.
    fixes = [{**case, "repo": data["repo"], "repo_labels": ", ".join(data["repo_labels"])} for case in data["fixes"]]
    if "duplicates" in wanted:
        eval_duplicates(data["repo"], data["duplicates"][:limit], results.setdefault("duplicates", []))
    model_sections = [section for section in wanted if section != "duplicates"]
    if model_sections and (down := _mcp_server_down()):
        raise SystemExit(f"Skipped {' and '.join(model_sections)}: no MCP server at {down}. Start it first: "
                         "without it the agent answers with no tools.")
    if "localization" in wanted:
        await eval_model("localization", "github_bug_fixer", fixes[:limit], LOCALIZE,
                         score_localization, results.setdefault("localization", []))
    if "labels" in wanted:
        labelled = [case for case in fixes if case["labels"]]
        await eval_model("labels", "issue_triage", labelled[:limit], LABEL,
                         score_labels, results.setdefault("labels", []))


def summarize(rows: list[dict]) -> dict:
    """Case counts plus the mean of every score (true/false scores become a share)."""
    scored = [row for row in rows if "error" not in row]
    summary = {"cases": len(rows), "errors": len(rows) - len(scored)}
    for key, value in (scored[0].items() if scored else ()):
        if isinstance(value, (bool, float)):
            summary[key] = round(mean(row[key] for row in scored), 3)
    if rows and not scored:
        summary["first_error"] = rows[0]["error"]
    return summary


def _drop_traceback(record: logging.LogRecord) -> bool:
    record.exc_info = record.exc_text = None
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Score the agents against a dataset from build_dataset.py.")
    parser.add_argument("dataset")
    parser.add_argument("--only", choices=SECTIONS)
    parser.add_argument("--limit", type=int, help="most cases per section")
    parser.add_argument("-o", "--output", default="results.json")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")  # a Windows console cannot print every character in an error
    for handler in logging.getLogger().handlers:  # the MCP server import installs one
        handler.addFilter(_drop_traceback)  # ADK logs a traceback per failed case; the one-line error is enough
    data = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    results: dict[str, list[dict]] = {}
    try:
        asyncio.run(run_sections(data, [args.only] if args.only else list(SECTIONS), args.limit, results))
    finally:  # also on Ctrl-C: finished model cases cost money
        summary = {section: summarize(rows) for section, rows in results.items()}
        report = {"repo": data["repo"], "dataset": args.dataset, "summary": summary, "cases": results}
        Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\n{data['repo']}: per-case results in {args.output}")
        for section, numbers in summary.items():
            print(f"{section}: " + " ".join(f"{k}={v}" for k, v in numbers.items() if k != "first_error"))
            if "first_error" in numbers:
                hint = "GITHUB_TOKEN" if section == "duplicates" else "MODEL, its API key and MCP_SERVER_URL"
                print(f"  no case could be scored. First error: {numbers['first_error']}\n  Check {hint}.")
