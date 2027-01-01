import os
import uvicorn
from google.adk.cli.fast_api import get_fast_api_app

# ADK serves every agent package found in this folder (here: github_bug_fixer/),
# with the web UI at / and a health check at /health.
# Sessions are kept in sqlite under each agent's .adk/ folder unless
# SESSION_SERVICE_URI points at a database.
app = get_fast_api_app(
    agents_dir=os.path.dirname(os.path.abspath(__file__)),
    web=True,
    # e.g. postgresql+asyncpg://user:pass@host/db, so sessions survive restarts.
    session_service_uri=os.getenv("SESSION_SERVICE_URI") or None,
    # Upper bound on model calls for one user message: stops a runaway tool loop.
    max_llm_calls=int(os.getenv("MAX_LLM_CALLS", "60")),
)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port)
