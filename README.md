# Open Source Issue Agent

**Website:** https://bugfixai-agent-site.vercel.app · **Skill pack on Agensi (free):** https://www.agensi.io/skills/github-issue-triage-bug-fixer-first-contributionmentor

Tools for the people who keep open source running. It reads the issue tracker and the code, so a
maintainer starts each report from an analysis, and a new contributor starts from an
understanding of the project.

**For maintainers**

- **A weekly queue, with no AI and no API key.** One issue, kept up to date, with the three
  things that matter most today, pull requests waiting for a first review, unanswered, unlabelled
  and stale issues, and who has claimed each starter issue. It is built from GitHub search, so it
  costs nothing and cannot hallucinate.
- **Triage on demand.** Label an issue `ai-triage` and get its type, likely duplicates with
  evidence, what is missing to reproduce it, the files involved, suggested labels, and a drafted
  reply asking for the missing details.
- **Root cause on demand.** Label an issue `ai-fix` and get the cause with file and line, the
  proposed change, and a handoff brief you can give to a contributor or a coding agent that can
  run your tests.

**For contributors** (first-timers, Google Summer of Code and LFX Mentorship applicants)

- Finds issues that are really available: unassigned, with no open pull request and no recent claim.
- Reads the project's contribution rules and AI policy first, and quotes them.
- Explains the code an issue touches and checks you understood it. It does not write your
  proposal, your comments or your patch.

**What it will not do.** A quarter of incoming pull requests are now judged to be AI slop, and
projects such as LLVM and Rust ban AI text posted without a human's approval. So the Action and
the hosted agents:

- post nothing unless a maintainer asked for it, and mark what they post as AI-generated;
- never open a pull request on a starter issue, and open others as drafts marked untested
  (a normal pull request only where the repository's plan has no drafts);
- never close, merge, assign or invent a label.

The Action also switches off every image, outside link, @-mention and HTML tag in a comment before
posting it, and flags any file the analysis cites that does not exist.

The skills run inside your own coding agent, under your control. They follow the same rules, ask
before every post, and can do more on request, such as closing a duplicate you have confirmed.

It does not try to be an automatic bug fixer. Tools that run your test suite do that better. It
gets a maintainer to the cause and hands over cleanly.

## Four ways to use it

| | What it is | Use it when |
|---|---|---|
| **[GitHub Action](#github-action)** | `action.yml`: the weekly queue, and triage or root cause as an issue comment | You maintain a repository and want nothing to host |
| **[Skills](#skills)** | `skill/`, three `SKILL.md` workflows for coding agents | You work in Claude Code, Codex, Antigravity, Cursor or Gemini CLI |
| **[MCP server](#mcp-server-in-your-agent)** | `mcp_server/`, 13 GitHub tools over MCP | You want any MCP-capable agent to use the queue, duplicate finder and the rest |
| **[Standalone agents](#standalone-agents)** | `adk_agent/`, three Google ADK agents with a web chat UI | You want a self-hosted chat app, locally or on Cloud Run |

## Contents

- [GitHub Action](#github-action)
- [Skills](#skills)
- [MCP server in your agent](#mcp-server-in-your-agent)
- [Standalone agents](#standalone-agents)
- [MCP tools](#mcp-tools)
- [Configuration](#configuration)
- [Safety](#safety)
- [Tests](#tests)
- [Measuring quality](#measuring-quality)
- [Deploy to Google Cloud Run](#deploy-to-google-cloud-run)
- [Scaling](#scaling)
- [Maintenance](#maintenance)
- [Website](#website)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Contributing](#contributing)
- [License](#license)

---

## GitHub Action

### The weekly queue (no AI, no key)

Copy [`examples/maintainer-queue.yml`](examples/maintainer-queue.yml) to
`.github/workflows/` in your repository. That is the whole setup.

```yaml
name: Maintainer queue
on:
  schedule:
    - cron: "0 6 * * 1"   # Mondays 06:00 UTC
  workflow_dispatch:
permissions:
  contents: read
  issues: write
  pull-requests: read
jobs:
  queue:
    runs-on: ubuntu-latest
    steps:
      - uses: sohammishra864-wq/BUG_FIX_AI-AGENT@main
        with:
          mode: queue
```

It creates one issue called "Maintainer queue", labelled `maintainer-queue`, and rewrites it each
run, so you get one place to look instead of a notification per item. It finds its issue by that
label, which only maintainers can apply. Issue titles are shown as code, so a title cannot mention
people or link anywhere. The top three are chosen by fixed rules: urgent-looking
reports from the last 30 days, then recent first-time contributors waiting longest for a first
review (a slow first review is the main reason newcomers do not come back), then the newest items
with no response.

### AI triage and root cause, on a label

Copy [`examples/ai-triage.yml`](examples/ai-triage.yml), add your model API key as the repository
secret `GOOGLE_API_KEY`, and create the labels `ai-triage` and `ai-fix`. Labelling an issue is
then the whole workflow.

- **Only people who can label issues can start it,** so strangers cannot spend your API budget.
- **The job that runs the model can only read.** A second job, which never runs a model, posts
  the comment. The example file sets this up.
- **The comment is collapsed and marked as AI-generated.** Images, links that leave your
  repository, @-mentions and HTML are switched off, and it is cut at 6,000 characters.
- **The tools can only read your repository.** The Action limits them to the repository it runs
  in, whatever the issue text says.
- **Files are checked.** If the analysis cites a path that is not in your repository, the comment
  says so at the top.
- **It fails instead of guessing.** If the tools cannot be reached, the run stops; the model is
  never asked to analyze code it could not read.
- **Starter issues are left alone.** `ai-fix` on an issue labelled `good first issue` posts a
  short note instead of an answer.
- **Other models:** set `model:` to a LiteLLM name such as `openai/gpt-5` and provide that
  provider's key in `env:`. Gemini's free tier is enough for a small project.

Inputs: `mode` (`queue`, `triage`, `fix`), `issue-number`, `model`, `stale-days`, `post`
(`false` returns the Markdown as the `result` output without posting), `github-token`.

Pin the action to a release tag or commit instead of `@main` once you rely on it.

---

## Skills

`skill/` is a pack of three skills. Each is one Markdown file that tells a coding agent how to do
the job with the GitHub CLI. They need `gh` (signed in with `gh auth login`) and `git`, and no API
keys of their own.

| Skill | For | Ask it |
|---|---|---|
| `issue-triage` | Maintainers | "What needs my attention in owner/repo?" · "Triage #42" · "Find duplicates of #42" |
| `github-bug-fixer` | Maintainers and contributors | "Fix issue #42 in owner/repo" · "Find the root cause of this issue" |
| `first-contribution` | New contributors, GSoC and LFX applicants | "Find me a good first issue in owner/repo" · "Help me prepare for GSoC with this project" |

Unlike the hosted agents, a skill runs in your local clone, so `github-bug-fixer` can write a
failing test and run the project's test suite before it proposes anything.

**Install from Agensi:** the pack is listed free at
https://www.agensi.io/skills/github-issue-triage-bug-fixer-first-contributionmentor

**Install by hand:** copy the folders inside `skill/` into your agent's skills folder. For Claude Code
that is `.claude/skills/` in a project or `~/.claude/skills/` for every project. Other agents that
read `SKILL.md` have their own folder; check their documentation.

**Package for a marketplace:** zip the pack, or a single skill folder.

```powershell
Compress-Archive -Path skill\* -DestinationPath open-source-maintainer-pack.zip
```

---

## MCP server in your agent

With `MCP_TRANSPORT=stdio` the server runs as a subprocess of your agent.

```bash
pip install -r github-bug-agent/mcp_server/requirements.txt
```

Claude Code:

```bash
claude mcp add github-bug-tools -e GITHUB_TOKEN=ghp_xxx -e MCP_TRANSPORT=stdio \
  -- python /absolute/path/to/github-bug-agent/mcp_server/main.py
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.github-bug-tools]
command = "python"
args = ["/absolute/path/to/github-bug-agent/mcp_server/main.py"]
env = { GITHUB_TOKEN = "ghp_xxx", MCP_TRANSPORT = "stdio" }
```

Antigravity, Cursor, Gemini CLI and most other agents take the common `mcpServers` JSON:

```json
{
  "mcpServers": {
    "github-bug-tools": {
      "command": "python",
      "args": ["/absolute/path/to/github-bug-agent/mcp_server/main.py"],
      "env": { "GITHUB_TOKEN": "ghp_xxx", "MCP_TRANSPORT": "stdio" }
    }
  }
}
```

Add `ALLOW_WRITES=true` to the environment to enable the label, comment and pull request tools.

---

## Standalone agents

Two services: `adk_agent` serves three agents and the chat UI, `mcp_server` does all GitHub
access. The agents never call GitHub directly.

| Agent | Job | Can write |
|---|---|---|
| `issue_triage` | The queue, triage of one issue, duplicates, drafted replies | Labels, after you approve |
| `github_bug_fixer` | Root cause, proposed change, handoff brief | A comment or a draft pull request, after you approve |
| `contributor_guide` | Available issues, the project's rules, explaining the code | Nothing |

Pick the agent in the web UI's menu. Each one has a short prompt and only the tools its job
needs, which keeps a small, cheap model on track and means the mentor cannot post anything.

**Add your own agent:** copy one of the folders in `adk_agent/`, rename it, and edit the
instruction and the tool lists in its `agent.py`. `shared.py` supplies the model, the MCP
connection and the rules every agent follows. ADK serves every folder that defines `root_agent`.

```
Browser (ADK web UI)
      │
      ▼
┌──────────────────────────────┐  MCP, streamable  ┌──────────────────────────────┐
│ adk_agent  (port 8080)       │  HTTP at /mcp     │ mcp_server  (port 8080)      │
│                              │ ────────────────▶ │                              │
│ FastAPI + ADK web UI         │ ◀──────────────── │ "github-bug-tools"           │
│ 3 agents, one per job        │   JSON results    │  10 read tools               │
│ Model: $MODEL                │                   │  3 write tools (opt-in)      │
│ Sessions: sqlite, or a DB    │                   └──────────────┬───────────────┘
└──────────────────────────────┘                                  │ PyGithub
   needs the model's API key                                      ▼
                                                           GitHub REST API
                                                           needs GITHUB_TOKEN
```

### With Docker Compose

```bash
cd github-bug-agent
cp .env.example .env        # fill in GITHUB_TOKEN and GOOGLE_API_KEY
docker compose up --build
```

- Agent UI: http://localhost:8080 (health check: `/health`)
- MCP server: http://localhost:8081/mcp

Both ports are bound to `127.0.0.1`, so other machines on your network cannot reach them.

### Without Docker (Python 3.11+)

```bash
# terminal 1: MCP server on 8081, which is the agent's default
cd github-bug-agent/mcp_server
pip install -r requirements.txt
GITHUB_TOKEN=ghp_xxx PORT=8081 python main.py

# terminal 2: agent on 8080
cd github-bug-agent/adk_agent
pip install -r requirements.txt
GOOGLE_API_KEY=xxx python main.py
```

On Windows PowerShell, set the variables first with `$env:GITHUB_TOKEN="ghp_xxx"; $env:PORT="8081"` and so on.

### Use another model

The agent defaults to Gemini. Set `MODEL` to any [LiteLLM](https://docs.litellm.ai/docs/providers)
`provider/model` name and set that provider's API key:

```bash
MODEL=openai/gpt-5                   OPENAI_API_KEY=...
MODEL=anthropic/claude-sonnet-5-6    ANTHROPIC_API_KEY=...
MODEL=ollama_chat/llama3.3           # local, no key
```

The model must support tool calling. Docker Compose passes through the Google, OpenAI and
Anthropic keys; for another provider, add its variable to the `adk_agent` service in
`docker-compose.yml`.

### Example prompts

```
What needs my attention in myusername/myrepo?
Triage issue #7 in myusername/myrepo
Analyze bug issue #1234 in psf/requests and suggest a fix
Fix issue #7 in myusername/myrepo and open a pull request
Find me a good first issue in psf/requests
```

### One prompt from the command line

```bash
cd github-bug-agent/adk_agent
python run_once.py --agent issue_triage "Triage issue #7 in myusername/myrepo"
```

It prints the answer and exits. The GitHub Action uses this.

### What `github_bug_fixer` does

1. `get_issue_details`: reads the issue and its comments, then `check_issue_availability` and `find_similar_issues` check that it is not taken or a duplicate.
2. `search_code` and `list_repo_files`: finds the code behind the symbols and error messages in the issue.
3. `get_file_content`: reads the relevant files, page by page, with line numbers.
4. Writes the analysis: **Bug Analysis** (issue, root cause, affected files), **Fix** (before and after), **Implementation Steps**, **Testing**, and a **Handoff brief** to give to whoever writes and tests the final patch.
5. Offers to post it as a comment or open a draft pull request, after reading the project's AI policy if you do not maintain the repository. ADK shows an approval prompt before either tool runs.

---

## MCP tools

| Tool | Arguments | Returns |
|------|-----------|---------|
| `list_repo_issues` | `repo_name`, `label="bug"` (`""` = all), `max_issues=5` (max 20) | Open issues, pull requests excluded |
| `get_issue_details` | `repo_name`, `issue_number` | Body (first 20,000 characters), labels, assignees, the newest 30 comments (4,000 characters each) |
| `list_repo_files` | `repo_name`, `path=""`, `ref=""`, `recursive=false` | One folder, or with `recursive` the whole tree (max 500 entries) |
| `get_file_content` | `repo_name`, `file_path`, `ref=""`, `start_line=1` | Up to 400 numbered lines, and `next_start_line` when there is more |
| `search_issues` | `repo_name`, `query`, `max_results=10` (max 30) | Issues and pull requests matching a GitHub search query: duplicates, unanswered, unlabelled, stale, waiting for review |
| `search_code` | `repo_name`, `query`, `max_results=10` (max 20) | Matching files with the fragments that matched. Uses GitHub code search (default branch only), or `git grep` on a local checkout when `LOCAL_REPO_PATH` is set |
| `maintainer_queue` | `repo_name`, `stale_days=90` | The top three, unanswered issues, pull requests waiting for review, unlabelled and stale issues, and who is on each starter issue |
| `find_similar_issues` | `repo_name`, `issue_number`, `max_results=8` (max 15) | Possible duplicates, open and closed, ranked by shared wording with a score from 0 to 1. Candidates to check, not verdicts |
| `check_issue_availability` | `repo_name`, `issue_number` | Whether an issue is free: assignees, open pull requests that reference it, and recent "can I work on this?" comments |
| `get_contribution_rules` | `repo_name` | Up to 4 files (CONTRIBUTING, the pull request template, any AI policy), plus up to 25 lines from them that mention AI tools |
| `add_labels` ✎ | `repo_name`, `issue_number`, `labels` | Labels applied. Uses existing labels only and never creates one |
| `post_fix_comment` ✎ | `repo_name`, `issue_number`, `fix_suggestion` | Comment URL |
| `create_fix_pr` ✎ | `repo_name`, `issue_number`, `file_path`, `old_code`, `new_code`, `explanation` | URL of a draft pull request marked AI-generated and untested (a normal one where the plan has no drafts). Replaces one exact snippet on the branch `bugfix/issue-N`; nothing is created if the snippet does not match. Call once per file. Refuses starter issues and files under `.github/` |

✎ Write tools exist only when the server runs with `ALLOW_WRITES=true`.

`repo_name` must be exactly `owner/repo`, and paths must stay inside the repository. Errors come
back as JSON, `{"error": true, "code": ..., "message": ...}` with a `hint` where there is one, and
one of these codes: `NOT_FOUND`, `RATE_LIMITED`, `PATH_IS_DIRECTORY`, `BINARY_FILE`,
`FILE_TOO_LARGE`, `SNIPPET_NOT_FOUND`, `SNIPPET_NOT_UNIQUE`, `BRANCH_EXISTS`, `POLICY_BLOCKED`,
`INVALID_INPUT`, `REPO_NOT_ALLOWED`, `CONFIG_ERROR`, `PERMISSION_DENIED`, `GITHUB_API_ERROR`,
`UNEXPECTED_ERROR`.

---

## Configuration

| Variable | Used by | Default | Notes |
|----------|---------|---------|-------|
| `GITHUB_TOKEN` | mcp_server | required | See [GitHub token](#github-token) below |
| `ALLOW_WRITES` | mcp_server | `false` | `true` registers `add_labels`, `post_fix_comment` and `create_fix_pr` |
| `ALLOWED_REPOS` | mcp_server | any | Comma-separated `owner/repo` list. The tools refuse every other repository. Set it whenever the token can read private repositories |
| `ALLOWED_HOSTS` | both | localhost only | Extra host names the services answer to, such as your domain. Requests addressed to any other name are rejected |
| `MCP_TRANSPORT` | mcp_server | HTTP | `stdio` to run as a subprocess of another agent |
| `LOCAL_REPO_PATH`, `LOCAL_REPO_NAME` | mcp_server | unset | Path of a local checkout and its `owner/repo`. `search_code` then uses `git grep` for that repository, with no rate limit |
| `MODEL` | adk_agent | `gemini-3.5-flash-lite` | A Gemini model, or a LiteLLM `provider/model` name |
| `GOOGLE_API_KEY` | adk_agent | required for Gemini | From https://aistudio.google.com/app/apikey. Other providers use their own key variable |
| `MCP_SERVER_URL` | adk_agent | `http://localhost:8081/mcp` | Must end in `/mcp` |
| `SESSION_SERVICE_URI` | adk_agent | sqlite locally, memory on Cloud Run | A database URL such as `postgresql+asyncpg://user:pass@host/db`. Needed to run more than one agent instance |
| `MAX_LLM_CALLS` | adk_agent | `60` | Most model calls one user message may trigger. Stops a runaway tool loop from running up a bill |
| `PORT` | both | `8080` | |

Copy `.env.example` to `.env` and fill in the values. `.env` is listed in `.gitignore`.

### GitHub token

Give the token the least access that does the job.

- **Recommended:** a fine-grained token limited to the repositories you want the agent to work on,
  with *Contents: read*, *Issues: read* and *Metadata: read*. For `ALLOW_WRITES=true` add
  *Issues: write* (labels and comments), and *Contents: write* plus *Pull requests: write* (pull requests).
- **Simplest:** a classic token with `repo` scope. It can read and write every repository you can.

Set an expiry date and put a reminder in your calendar: when the token expires every tool returns `CONFIG_ERROR`.

---

## Safety

Issue text is written by strangers and read by a model, so assume the model can be talked into
anything. These are the limits that hold even then.

- **Writes need a person.** The write tools are not registered unless `ALLOW_WRITES=true`, and the
  hosted agents stop and ask you to approve each call. A test drives the agent with a scripted
  model that tries to label an issue, and checks the tool does not run.
- **A repository boundary.** `repo_name` must be exactly `owner/repo`, paths cannot contain `..`,
  and searches cannot be widened with `repo:`, `org:` or `user:`. With `ALLOWED_REPOS` set, the
  tools refuse every other repository. Set it if your token can read private repositories;
  otherwise one injected issue could ask for their contents. The Action always sets it.
- **Each agent has only its own tools.** The contributor guide has no write tools. The Action
  gives its model no write tools at all; a fixed step posts the comment.
- **Posted comments are defused.** Before the Action posts a model's answer it switches off every
  image, link outside your repository, @-mention and HTML tag, so an injected instruction cannot
  leak data through an image address, send readers to another site or notify people. The text
  stays readable; code blocks are left exactly as written. The tests run 22 known attacks through
  a real Markdown parser.
- **Starter issues and workflows are protected.** `create_fix_pr` and the Action's `fix` mode
  refuse issues labelled `good first issue`, and `create_fix_pr` refuses files under `.github/`.
- **The services answer only to their own name.** Neither service has a login. Compose binds them
  to localhost, both reject requests addressed to any other host name (which stops a web page in
  your browser from reaching them), and the Cloud Run deployment is private by default. Whoever
  can reach them still acts with your GitHub token and model key.
- **Built for your own repositories.** The agents and skills offer to post only where you maintain
  the project or it welcomes the contribution, and they read the project's AI policy first.
- **Review every fix.** Nothing is merged for you. A pull request from this agent is untested and
  needs the same review and test run as one from a person.

What this does not cover: comments and pull request text that you approve in the chat app are
posted as the model wrote them, so read them before approving. And a model can still be wrong or
misled about the content of its analysis; the limits above are about what it can reach and post.

---

## Tests

```bash
pip install pytest markdown-it-py -r github-bug-agent/mcp_server/requirements.txt -r github-bug-agent/adk_agent/requirements.txt
python -m pytest github-bug-agent/mcp_server
python -m pytest github-bug-agent/adk_agent
python -m pytest github-bug-agent/eval
```

Run them separately, because both services have a module called `main`. All 82 tests run offline,
with no token and no model.

- **Server (37):** error mapping, file paging, local code search, duplicate ranking, claim
  detection, the queue's top three, the AI-policy reader, label matching, draft pull requests, and
  the repository boundary.
- **Agents (35):** the comment sanitizer against known attacks, and the whole agent loop driven by
  a scripted stand-in for the model against a real server: tool calls travel over MCP, write
  tools wait for approval, an agent cannot use a tool it was not given, every prompt only names
  tools that agent has, and the runner refuses to answer when the tools are unreachable.
- **Eval (10):** the scoring functions and the dataset helpers.

---

## Measuring quality

`github-bug-agent/eval/` scores the agents against a repository's own history, so a change to a
prompt or a tool can be judged by numbers instead of by feel.

| Number | Question it answers | Needs a model |
|---|---|---|
| Duplicate recall | For issues closed as duplicates, does `find_similar_issues` return the original? | No |
| File recall and precision | Does `github_bug_fixer` name the files the real fix touched? | Yes |
| Label F1 | Do `issue_triage`'s suggested labels match what maintainers applied? | Yes |

See [`github-bug-agent/eval/README.md`](github-bug-agent/eval/README.md) for the commands and the
caveats.

**Measured so far** (January 2027):

| What | Repository | Cases | Result |
|---|---|---|---|
| Duplicate recall, top 8 | psf/requests | 20 known pairs | 55% |
| Duplicate recall, top 3 | psf/requests | 20 known pairs | 45% |
| Duplicate recall, top 8 | pallets/flask | 20 known pairs | 55% |
| Duplicate recall, top 3 | pallets/flask | 20 known pairs | 40% |

So the duplicate finder surfaces the original for about half of real duplicates. It misses the
ones that describe the same fault in different words. Twenty cases is a small sample: one case
moves the result by five points.

File recall and label F1 have not been measured yet. Each agent has been run end to end against
a live model (`gemini-3.5-flash-lite`) on one real issue, which shows they work, not how often
they are right. The datasets behind these numbers are built from other projects' issues, so they
are not stored in this repository; `build_dataset.py` recreates them.

---

## Deploy to Google Cloud Run

### One-time setup

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="us-central1"
gcloud config set project $PROJECT_ID

gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  secretmanager.googleapis.com artifactregistry.googleapis.com

echo -n "ghp_your_token"  | gcloud secrets create github-token   --data-file=-
echo -n "your_gemini_key" | gcloud secrets create gemini-api-key --data-file=-
```

Each service runs as its own service account that can read only its own secret:

```bash
gcloud iam service-accounts create bug-mcp   --display-name="Bug agent: MCP server"
gcloud iam service-accounts create bug-agent --display-name="Bug agent: ADK agent"

gcloud secrets add-iam-policy-binding github-token --role=roles/secretmanager.secretAccessor \
  --member="serviceAccount:bug-mcp@$PROJECT_ID.iam.gserviceaccount.com"
gcloud secrets add-iam-policy-binding gemini-api-key --role=roles/secretmanager.secretAccessor \
  --member="serviceAccount:bug-agent@$PROJECT_ID.iam.gserviceaccount.com"
```

The Cloud Build service account needs to deploy to Cloud Run (`roles/run.admin`), act as those two
service accounts (`roles/iam.serviceAccountUser`) and create the Artifact Registry repository
(`roles/artifactregistry.admin`).

### Deploy

```bash
cd github-bug-agent
gcloud builds submit --config cloudbuild.yaml \
  --substitutions=_REGION=us-central1,_GITHUB_SECRET=github-token,_GEMINI_SECRET=gemini-api-key
```

`cloudbuild.yaml` builds both images, deploys `github-mcp-server` as a private service, deploys
`github-bug-agent` pointing at it, and lets the agent's service account invoke the MCP server.
The agent authenticates to the MCP server with a Google ID token that it renews every 45 minutes.

Other substitutions:

| Substitution | Default | Meaning |
|---|---|---|
| `_MODEL` | `gemini-3.5-flash-lite` | Model the agent uses |
| `_ALLOW_WRITES` | `false` | Enables the label, comment and pull request tools |
| `_AGENT_ACCESS` | `--no-allow-unauthenticated` | Who may reach the agent |
| `_MCP_MAX_INSTANCES` | `5` | Upper limit of MCP server instances |
| `_AGENT_MAX_INSTANCES` | `1` | Upper limit of agent instances. Raise it only together with `_SESSION_SECRET` |
| `_SESSION_SECRET` | empty | Name of a secret holding the session database URL. See [Scaling](#scaling) |

To use a non-Gemini model on Cloud Run, store that provider's key as a secret and change the
`SECRETS=` line in step 8 of `cloudbuild.yaml` to set its variable (for example `OPENAI_API_KEY`).

### Open the agent

The agent is private by default. Reach it through an authenticated tunnel:

```bash
gcloud run services proxy github-bug-agent --region $REGION --port 8080
# then open http://localhost:8080
```

### Clean up

```bash
gcloud run services delete github-bug-agent  --region $REGION
gcloud run services delete github-mcp-server --region $REGION
gcloud secrets delete github-token
gcloud secrets delete gemini-api-key
gcloud artifacts repositories delete bug-agent-repo --location $REGION
```

---

## Scaling

**MCP server.** It keeps no state between requests, so you can run as many instances as you like
behind any load balancer. Raise `_MCP_MAX_INSTANCES` on Cloud Run, or the replica count elsewhere.

**Agent.** Chat sessions are its only state. By default they live in a sqlite file inside the
container (in memory on Cloud Run), which ties a conversation to one instance. To run several instances, point every
instance at one shared database:

```bash
SESSION_SERVICE_URI=postgresql+asyncpg://user:password@host:5432/bugagent
```

ADK creates its tables on first start. On Cloud Run, store that URL as a secret, grant `bug-agent`
access to it, and deploy with `_SESSION_SECRET=<secret name>,_AGENT_MAX_INSTANCES=10`.

**What actually limits you** is not the containers:

| Limit | Ceiling | What to do |
|---|---|---|
| GitHub API, per token | 5,000 requests an hour, shared by every user | One analysis uses roughly 10 to 30 requests. Past a few hundred analyses an hour, switch the server to a GitHub App, which gets its own limit per installation |
| GitHub code search | About 10 searches a minute | The agent falls back to the file tree and direct reads when it gets `RATE_LIMITED` |
| Model provider | Your plan's requests and tokens per minute | Raise the quota, or set `MODEL` to a cheaper or faster model |
| Cost per message | Bounded by `MAX_LLM_CALLS` | Lower it to cap spend, raise it for very large repositories |

The server does not wait for an hourly rate limit to reset. It usually returns `RATE_LIMITED`
within seconds; when GitHub asks for a short pause it waits that long, up to three times, and then
returns the same error. A busy hour degrades into clear errors instead of hung requests.

**One token means one tenant.** Every user of a deployment acts as the owner of `GITHUB_TOKEN`.
To serve separate customers, run one deployment per customer or move to a GitHub App.

Outside Cloud Run, the MCP server has no authentication of its own. Keep it on a private network
that only the agent can reach.

---

## Maintenance

What breaks a project like this is not its own code. The original version stopped working
within a year because its model was retired and three libraries changed their APIs. The setup
below is there to make that visible early.

- **Continuous integration** (`.github/workflows/ci.yml`) runs on every push and pull request. It
  runs the tests, checks that every agent still loads against the installed ADK, builds both
  containers, starts them and calls their health, session and tool-list endpoints, and runs the
  Action's queue mode on this repository.
- **Dependabot** (`.github/dependabot.yml`) opens one grouped pull request a week each for Python
  packages, base images and GitHub Actions. If CI is green, merge it. If it is red, the failing
  step tells you which library changed.
- **Versions are pinned** in both `requirements.txt` files, so a deployment only changes when you
  merge an update.

Things only you can keep an eye on:

| What | How often | Where |
|---|---|---|
| Model retirement | When your provider announces it, usually months ahead | Change `MODEL`. No code change is needed |
| GitHub token expiry | Before the date you set | Replace the secret or `.env` value and restart |
| Write activity | When something looks off | The MCP server logs one `WRITE ...` line per label change, comment and pull request |
| Skill updates | When you change `SKILL.md` | Bump `version` in its front matter, re-zip, and upload the new version to the marketplace |

To release: merge to `main` with CI green, then for Cloud Run run the `gcloud builds submit`
command again. Each build is tagged with its build ID, so you can roll back with
`gcloud run services update-traffic`.

---

## Website

The landing page is live at https://bugfixai-agent-site.vercel.app. Its source is `site/`: one
HTML file, one stylesheet and a few icons. There is no build step and no framework, so any static
host can serve it.

It is deployed on Vercel, which redeploys it on every push to `main`. To set up your own copy:

1. In Vercel, choose **Add New → Project** and import this repository.
2. Set **Root Directory** to `site`.
3. Leave **Framework Preset** on "Other" and the build and output settings empty.
4. Deploy.

To look at it locally, open `site/index.html` in a browser.

The page's numbers (tools, agents, tests, duplicate recall) are written by hand. Update them in
`site/index.html` when they change here. Its layout is adapted from the Design Documentation
Template by thedesignsystem.guide, a Figma Community file.

---

## Project structure

```
.github/
├── workflows/ci.yml           # tests, agent load check, container smoke test
└── dependabot.yml             # weekly dependency updates
action.yml                     # GitHub Action: weekly queue, triage, root cause
examples/                      # workflows to copy into your repository
site/                          # the landing page (static; deploy on Vercel with root directory `site`)
skill/                         # the skill pack for coding agents
├── issue-triage/SKILL.md
├── github-bug-fixer/SKILL.md
└── first-contribution/SKILL.md
github-bug-agent/
├── adk_agent/
│   ├── main.py                # FastAPI app from ADK (web UI, sessions, /health)
│   ├── run_once.py            # one prompt in, answer out (used by the Action)
│   ├── postprocess.py         # makes a model's answer safe to post as a comment
│   ├── test_postprocess.py    # the sanitizer against known attacks
│   ├── test_agent_loop.py     # the agent loop with a scripted model and a real server
│   ├── shared.py              # model, MCP connection and rules common to all agents
│   ├── issue_triage/          # one folder per agent, each with its agent.py
│   ├── github_bug_fixer/
│   ├── contributor_guide/
│   ├── requirements.txt
│   └── Dockerfile
├── mcp_server/
│   ├── main.py                # MCP server: 13 GitHub tools, error mapping
│   ├── test_main.py           # offline tests
│   ├── requirements.txt
│   └── Dockerfile
├── eval/                      # scores the agents against a repository's history
├── docker-compose.yml         # local: agents on :8080, MCP server on :8081
├── cloudbuild.yaml            # Cloud Run deploy pipeline
└── .env.example
CONTRIBUTING.md                # how to contribute, and the AI policy
LICENSE                        # Apache 2.0
```

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---------|--------------------|
| The agent replies with a `CONFIG_ERROR` | `GITHUB_TOKEN` is missing, wrong or expired. Check that `.env` sits next to the compose file |
| `NOT_FOUND` on a repo you know exists | The repo is private and the token can't access it, or the name isn't in `owner/repo` form |
| The agent says it cannot label, comment or open a pull request | `ALLOW_WRITES` is not `true` on the MCP server |
| `PERMISSION_DENIED` when posting or opening a pull request | The token has no `repo` scope, or no write access to that repository |
| The agent starts but has no tools, or fails to connect | The MCP server isn't running, or `MCP_SERVER_URL` doesn't end in `/mcp` |
| 401/403 from the MCP server on Cloud Run | The IAM binding (step 9 of `cloudbuild.yaml`) didn't apply |
| A model error about an API key | The key for the provider of `MODEL` is missing or wrong |
| `Model ... not found` | The model name is wrong or retired. Check the provider's current model list |
| `RATE_LIMITED` | GitHub allows 5,000 requests an hour, and about 10 code searches a minute. Wait and retry |

To check that the MCP server is up:

```bash
curl -X POST http://localhost:8081/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

---

## Limitations

- **The hosted agents and the Action cannot run code.** They read the repository, so a proposed
  fix is never tested. Treat it as a diagnosis and hand the brief to something that runs your
  tests. The `github-bug-fixer` skill can run them, because it works in a local clone.
- **Quality is only partly measured.** Duplicate recall is about 55% (see
  [Measuring quality](#measuring-quality)). How often the root-cause and label suggestions are
  right has not been measured.
- **Duplicate detection is keyword-based.** It misses duplicates that describe the same fault in
  different words, which is roughly half of them.
- **The queue's top three follow fixed rules,** not judgement. They favour urgent-sounding titles
  and recent newcomers.
- **`create_fix_pr` needs push access.** It commits to a branch in the target repository. It does
  not fork, so it cannot open pull requests on repositories you can only read.
- **Code search covers the default branch only**, and GitHub does not index very large files or
  some forks.
- **Files over 1 MB cannot be read.** Use `search_code` to find the part you need.
- **Sessions are lost on restart by default.** They are stored in the container (in memory on
  Cloud Run) unless you set `SESSION_SERVICE_URI`. See [Scaling](#scaling).
- **Inline code in a posted comment may carry invisible characters.** The sanitizer inserts
  zero-width spaces to switch off links and mentions. Fenced code blocks that start in the first
  column are never touched, so copy code from those.
- **The write tools have only been tested against a fake.** Labels, comments and pull requests
  are covered by tests, not yet by a run against a real repository.
- **One GitHub identity per deployment.** All users share the one token.
- **Dependencies are pinned** to the versions this was tested with. The ADK and MCP SDKs change
  quickly; re-run the tests after upgrading them.

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). It includes this project's policy on AI-assisted
contributions, which every Google Summer of Code organization is now required to publish.

---

## License

[Apache License 2.0](LICENSE). You may use, change and redistribute this, including commercially,
as long as you keep the license and copyright notices.
