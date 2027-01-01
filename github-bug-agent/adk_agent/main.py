import os
import uvicorn
from google.adk.cli.fast_api import get_fast_api_app
from starlette.middleware.trustedhost import TrustedHostMiddleware

# ADK serves every agent package found in this folder (issue_triage/,
# github_bug_fixer/, contributor_guide/), with the web UI at / and a health
# check at /health. Without SESSION_SERVICE_URI, sessions are kept in sqlite
# under each agent's .adk/ folder locally, and in memory on Cloud Run.
app = get_fast_api_app(
    agents_dir=os.path.dirname(os.path.abspath(__file__)),
    web=True,
    # e.g. postgresql+asyncpg://user:pass@host/db, so sessions survive restarts.
    session_service_uri=os.getenv("SESSION_SERVICE_URI") or None,
    # Upper bound on model calls for one user message: stops a runaway tool loop.
    max_llm_calls=int(os.getenv("MAX_LLM_CALLS", "60")),
)

# The app has no login. Answering only to the names it is served under stops a
# web page in the operator's browser from reaching it on localhost by DNS
# rebinding. Cloud Run (K_SERVICE) is private and has its own front end.
# ALLOWED_HOSTS adds names (for example your domain) to the built-in ones.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["*"] if os.getenv("K_SERVICE") else
    ["localhost", "127.0.0.1", "[::1]", "adk_agent"]
    + [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()],
)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port)
