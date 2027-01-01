# Evaluation

Three numbers per repository, measured against that repository's own history. Run from
this folder, with both `requirements.txt` files and `pytest` installed.

```bash
set -a; source ../.env; set +a            # GITHUB_TOKEN, MODEL and its API key
python build_dataset.py psf/requests --limit 30           # writes data/psf__requests.json
python run_eval.py data/psf__requests.json --only duplicates   # needs only GITHUB_TOKEN
docker compose -f ../docker-compose.yml up -d mcp_server  # the agents' tools, on localhost:8081
python run_eval.py data/psf__requests.json --only localization --limit 10
python run_eval.py data/psf__requests.json --only labels -o labels.json
python -m pytest -q .                     # offline tests, no token or key needed
```

Without `--only` all three run. Per-case results and answers go to `-o` (`results.json`).

## What the numbers mean

Each is a mean over the scored cases. `errors` counts failed cases, which are left out.
- **duplicates** `recall_at_8`, `recall_at_3`: of the issues a maintainer closed as
  "duplicate of #N", the share where `find_similar_issues` put #N in its first 8 or 3.
- **localization** `recall`: share of the files the merged fix changed that the bug-fix
  agent named. `precision`: share of the paths its answer mentions that the fix changed.
  `any_fix_file_named`: share of cases with at least one right file. Tests, docs,
  changelogs, lock files and CI config are ignored on both sides.
- **labels** `f1`: overlap between the triage agent's `LABELS:` line and the labels the
  issue carries today (1.0 is identical). Issues without labels are skipped.

## Caveats

- The fix is already merged. GitHub code search only indexes the default branch, which
  contains it, and the issue's own comments often describe it. So the prompt forbids the
  issue tools and pins file reads to the commit before the fix. The model may ignore
  that, and code search stays allowed, so treat localization numbers as an upper bound.
- No LLM judge is used: published studies found judges accept 17 to 22 percent of wrong
  patches. Every score here is a comparison with what maintainers did.
- Small samples give noisy numbers: with 30 cases, one case moves a score by 3 points.
- Labels are today's, not those at filing. Duplicate pairs come from a comment regex.
