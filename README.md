# GitHub Bug Fixing Agent (Google ADK + MCP)

An AI agent that reads a GitHub issue, explores the repository's source code, finds the root
cause and proposes a fix. If you ask it to, it posts that fix as a comment on the issue.

It is made of two services:

- **`adk_agent/`**: a Google ADK agent (Gemini `gemini-2.0-flash`) with a web chat UI. It does all the reasoning.
- **`mcp_server/`**: a FastMCP server that wraps the GitHub REST API (via PyGithub) as 5 tools. It does all the GitHub access.

The agent never calls GitHub directly. It discovers and calls the MCP server's tools over SSE.

## Contents

- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [How the agent works](#how-the-agent-works)
- [One request, step by step](#one-request-step-by-step)
- [MCP tools](#mcp-tools)
- [Configuration](#configuration)
- [Run locally](#run-locally)
- [Deploy to Google Cloud Run](#deploy-to-google-cloud-run)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Known issues and limitations](#known-issues-and-limitations)

---

## Tech stack

| Layer | Technology |
|-------|------------|
| LLM | Google Gemini `gemini-2.0-flash` |
| Agent framework | Google ADK (`google-adk`): `Agent`, `MCPToolset`, built-in FastAPI web UI |
| Tool protocol | Model Context Protocol (`mcp`), FastMCP server, SSE transport |
| GitHub access | PyGithub |
| Web server | FastAPI + Uvicorn |
| Containers | Docker (`python:3.11-slim`), Docker Compose |
| Cloud | Cloud Run, Cloud Build, Artifact Registry, Secret Manager, IAM |

---

## Architecture

```
Browser (ADK web UI)
      │
      ▼
┌──────────────────────────────┐   MCP over SSE    ┌──────────────────────────────┐
│ adk_agent  (port 8080)       │ ────────────────▶ │ mcp_server  (port 8080)      │
│                              │                   │                              │
│ FastAPI + ADK web UI         │ ◀──────────────── │ FastMCP "github-bug-tools"   │
│ Agent "github_bug_fixer"     │   JSON results    │  list_repo_issues            │
│ Model: gemini-2.0-flash      │                   │  get_issue_details           │
│ MCPToolset (SseServerParams) │                   │  list_repo_files             │
│ Sessions: sqlite sessions.db │                   │  get_file_content            │
└──────────────────────────────┘                   │  post_fix_comment            │
        needs GOOGLE_API_KEY                       └──────────────┬───────────────┘
                                                                  │ PyGithub
                                                                  ▼
                                                           GitHub REST API
                                                           needs GITHUB_TOKEN
```

On Cloud Run the MCP server is private (`--no-allow-unauthenticated`). When the agent starts,
it fetches a Google ID token from the metadata server and sends it as a `Bearer` header.
Locally there is no metadata server, so that step fails without an error and no header is sent.

---

## How the agent works

The system prompt (`adk_agent/agent.py`) makes the agent follow a fixed sequence:

1. **`get_issue_details`**: read the issue title, body, labels and every comment.
2. **`list_repo_files`**: map out the repository layout.
3. **`get_file_content`**: read 1–3 or more relevant files, in this order of priority: files in stack traces, then files the issue names, then files next to those, then tests.
4. Write the fix in the fixed output format shown below.
5. Ask *"Would you like me to post this fix as a GitHub comment?"* and call **`post_fix_comment`** only if you say yes.

The prompt also tells it not to guess. It must not suggest a fix before reading code, and if it can't find the cause it should say what information it is missing.

### Output format

```
## Bug Analysis
**Issue:** one-line summary
**Root Cause:** technical explanation that cites the code it read
**Affected Files:** list of files and the role each plays
---
## Fix
BEFORE / AFTER code snippet
**Why this fix works:** 1–2 sentences
---
## Implementation Steps
1. … numbered steps
---
## Testing
- [ ] reproduce the bug
- [ ] confirm the fix
- [ ] edge case / regression test
```

### Error recovery

Every tool error comes back as JSON: `{"error": true, "code": ..., "message": ..., "hint": ...}`.
The agent handles each code like this:

| Code | Emitted when | Agent's response |
|------|--------------|------------------|
| `NOT_FOUND` | The repo, issue or path doesn't exist or can't be accessed | Calls `list_repo_files` to find the right path and retries |
| `RATE_LIMITED` | The GitHub rate limit was hit | Tells you to wait about 60 seconds and doesn't retry right away |
| `PATH_IS_DIRECTORY` | `get_file_content` was called on a folder | Lists that folder instead (the hint includes its contents) |
| `BINARY_FILE` | The file isn't UTF-8 text | Skips it and picks another file |
| `CONFIG_ERROR` | `GITHUB_TOKEN` isn't set | Tells you to check the token |
| `PERMISSION_DENIED` | GitHub replied "Resource not accessible" (usually a write without `repo` scope) | — |
| `GITHUB_API_ERROR` | Any other GitHub API error | — |
| `UNEXPECTED_ERROR` | Any other exception | — |

All of these come from a single `@_handle_github_errors` decorator in `mcp_server/main.py`.

---

## One request, step by step

Here is what happens when you type *"Analyze issue #42 in owner/repo"*:

1. **Startup.** `adk_agent/main.py` builds the ADK FastAPI app. Importing `agent.py` creates `root_agent` and its `MCPToolset`, which points at `MCP_SERVER_URL`.
2. **Tool discovery.** The `MCPToolset` opens an SSE connection to the MCP server and asks which tools it has. All 5 are returned with their names, argument schemas and docstrings, and are handed to Gemini as callable functions.
3. **Reasoning.** Gemini reads the system prompt and your message, then decides to call `get_issue_details(repo_name="owner/repo", issue_number=42)`.
4. **Tool call.** ADK sends that call to the MCP server as an MCP JSON-RPC message. The server runs the Python function, which calls GitHub through PyGithub, and returns a JSON string.
5. **Loop.** Gemini reads the result and calls `list_repo_files` and then `get_file_content` as many times as it needs, all through the same path.
6. **Answer.** Gemini writes the analysis in the fixed format, and the web UI shows it. The session is stored in `sessions.db`.
7. **Optional post.** If you reply "yes", Gemini calls `post_fix_comment` and the server creates the comment on the issue.

---

## MCP tools

| Tool | Arguments | Returns |
|------|-----------|---------|
| `list_repo_issues` | `repo_name`, `label="bug"` (`""` = all), `max_issues=5` (capped at 20) | Open issues: number, title, 400-char body preview, labels, author, URL |
| `get_issue_details` | `repo_name`, `issue_number` | Full body, labels, assignees, all comments |
| `list_repo_files` | `repo_name`, `path=""`, `ref=""` (default branch) | Folders first, then files, with type and size |
| `get_file_content` | `repo_name`, `file_path`, `ref=""` | File text, truncated at **10,000 chars** (`truncated: true`) |
| `post_fix_comment` | `repo_name`, `issue_number`, `fix_suggestion` (markdown) | Comment URL. The body is wrapped in an "AI Bug Fix Suggestion" header with a timestamp and a "review before applying" note |

`repo_name` is always written as `owner/repo`. The GitHub client is created on first use and then reused.

---

## Configuration

| Variable | Used by | Required | Notes |
|----------|---------|----------|-------|
| `GITHUB_TOKEN` | mcp_server | yes | A classic PAT with `repo` scope (to read issues and code and to write comments). Create one at https://github.com/settings/tokens |
| `GOOGLE_API_KEY` | adk_agent | yes | A Gemini API key from https://aistudio.google.com/app/apikey |
| `MCP_SERVER_URL` | adk_agent | no | Defaults to `http://localhost:8081/sse`. It must end in `/sse` |
| `PORT` | both | no | Defaults to `8080` |

Copy `.env.example` to `.env` and fill in the values. `.env` is listed in `.gitignore`.

---

## Run locally

### With Docker Compose

```bash
cd github-bug-agent
cp .env.example .env        # fill in GITHUB_TOKEN and GOOGLE_API_KEY
docker compose up --build
```

- Agent UI: http://localhost:8080 (health check: `/health`)
- MCP server: http://localhost:8081/sse

### Without Docker (Python 3.11+)

```bash
# terminal 1: MCP server on 8081, which is the agent's default
cd mcp_server
pip install -r requirements.txt
GITHUB_TOKEN=ghp_xxx PORT=8081 python main.py

# terminal 2: agent on 8080
cd adk_agent
pip install -r requirements.txt
GOOGLE_API_KEY=xxx python main.py
```

On Windows PowerShell, set the variables first with `$env:GITHUB_TOKEN="ghp_xxx"; $env:PORT="8081"` and so on.

### Example prompts

```
List open bug issues in psf/requests
Analyze bug issue #1234 in psf/requests and suggest a fix
Fix issue #7 in myusername/myrepo and post the fix as a comment
```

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

The Cloud Build and Cloud Run service accounts need `roles/secretmanager.secretAccessor`
on both secrets, and Cloud Build needs permission to deploy to Cloud Run.

### Deploy

```bash
gcloud builds submit --config cloudbuild.yaml \
  --substitutions=_REGION=us-central1,_GITHUB_SECRET=github-token,_GEMINI_SECRET=gemini-api-key
```

`cloudbuild.yaml` runs these steps:

1. Creates the Artifact Registry repo `bug-agent-repo` if it doesn't exist yet.
2. Builds and pushes `github-mcp-server`, then deploys it as a **private** service (512Mi, 0–5 instances) with `GITHUB_TOKEN` taken from Secret Manager.
3. Looks up the MCP server's URL and appends `/sse`.
4. Builds and pushes `github-bug-agent`, then deploys it as a **public** service (1Gi, 0–5 instances) with `GOOGLE_API_KEY` and `MCP_SERVER_URL` set.
5. Grants the agent's service account `roles/run.invoker` on the MCP server and prints the agent's URL.

### Clean up

```bash
gcloud run services delete github-bug-agent  --region $REGION
gcloud run services delete github-mcp-server --region $REGION
gcloud secrets delete github-token
gcloud secrets delete gemini-api-key
gcloud artifacts repositories delete bug-agent-repo --location $REGION
```

---

## Project structure

```
github-bug-agent/
├── adk_agent/
│   ├── agent.py           # root_agent: system prompt, MCPToolset, Cloud Run ID-token auth
│   ├── main.py            # FastAPI app from ADK (web UI, sqlite sessions) + /health
│   ├── __init__.py        # exposes the agent module to ADK
│   ├── requirements.txt
│   └── Dockerfile
├── mcp_server/
│   ├── main.py            # FastMCP server: 5 GitHub tools, error decorator, cached client
│   ├── requirements.txt
│   └── Dockerfile
├── docker-compose.yml     # local: agent on :8080, MCP server on :8081
├── cloudbuild.yaml        # Cloud Run deploy pipeline
├── .env.example
└── .gitignore
```

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---------|--------------------|
| `docker compose up` says no configuration file was found | The compose filename starts with a space. Rename it to `docker-compose.yml` |
| The agent replies with a `CONFIG_ERROR` | `GITHUB_TOKEN` isn't reaching the MCP server. Check that `.env` sits next to the compose file |
| `NOT_FOUND` on a repo you know exists | The repo is private and the token can't access it, or the name isn't in `owner/repo` form |
| `PERMISSION_DENIED` when posting a comment | The token has no `repo` scope, or a fine-grained token is missing Issues: write |
| The agent starts but no tools are available, or it fails to connect | The MCP server isn't running, or `MCP_SERVER_URL` doesn't end in `/sse` |
| 401/403 from the MCP server on Cloud Run | The IAM binding (step 9 of `cloudbuild.yaml`) didn't apply, or the ID token expired. Restart the agent revision |
| Gemini errors or a 400 about the API key | `GOOGLE_API_KEY` is missing or wrong |
| `RATE_LIMITED` | GitHub API limit reached (5,000 requests/hour for an authenticated token). Wait and retry |

To check that the MCP server is up, run `curl -N http://localhost:8081/sse`. It should keep the
connection open and send an `endpoint` event.

---

## Known issues and limitations

- **Filenames start with a space.** In the repo they are `" cloudbuild.yaml"` and `" docker-compose.yml"`, so `docker compose up` and `--config cloudbuild.yaml` won't find them. Rename them by removing the leading space.
- **`$SHORT_SHA` is empty in manual builds.** Cloud Build only fills it in for builds started by a trigger, so a manual `gcloud builds submit` produces an invalid image tag. Run the build from a trigger, or replace `$SHORT_SHA` with a fixed tag.
- **The MCP auth token expires.** The ID token is fetched once when the agent starts, and Google ID tokens last about 1 hour. An instance that runs longer than that will start getting 401 errors from the MCP server until it restarts.
- **Anyone can use the public agent.** The agent URL needs no login, and every request uses *your* GitHub token. Anyone with the link can read repos your token can see and post comments as you. Put authentication in front of it, or deploy it with `--no-allow-unauthenticated`.
- **Dependency versions aren't pinned.** `google-adk>=0.4.0` installs the newest release, but `main.py` uses the older `get_fast_api_app(agent_dir=..., session_db_url=...)` argument names. Pin the version that works for you.
- **Sessions don't last on Cloud Run.** `sessions.db` is stored in the container, so conversations are lost when an instance restarts.
- **Large files are cut off.** The agent only sees the first 10,000 characters of each file.
- **Review every fix.** The agent only suggests changes. It never edits code or opens PRs.
