"""Run one agent on one prompt and print its answer. For CI and scripts.

    python run_once.py --agent issue_triage "Triage issue #42 in owner/repo"

Needs the MCP server running (MCP_SERVER_URL) and the model's API key.
Exits 1 if the model gives no answer.
"""
import argparse
import asyncio
import importlib
import os
import sys

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types


async def run(agent_name: str, prompt: str) -> str:
    agent = importlib.import_module(f"{agent_name}.agent").root_agent
    # If the MCP server cannot be reached, ADK only logs it and lets the model
    # answer with no tools: a confident analysis of code it never read.
    if not sum([len(await toolset.get_tools()) for toolset in agent.tools]):
        raise RuntimeError("The agent has no tools. Is the MCP server running at MCP_SERVER_URL?")
    runner = InMemoryRunner(agent=agent, app_name=agent_name)
    session = await runner.session_service.create_session(app_name=agent_name, user_id="cli")
    answer = ""
    async for event in runner.run_async(
        user_id="cli",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
        # The same cost guard as the web app: a runaway tool loop stops here.
        run_config=RunConfig(max_llm_calls=int(os.getenv("MAX_LLM_CALLS", "60"))),
    ):
        if event.is_final_response() and event.content and event.content.parts:
            # Reasoning models also send their thinking as parts; that is not the answer.
            answer = "".join(part.text or "" for part in event.content.parts if not part.thought)
    await runner.close()
    return answer.strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run one agent on one prompt.")
    parser.add_argument("--agent", default="github_bug_fixer",
                        choices=["issue_triage", "github_bug_fixer", "contributor_guide"])
    parser.add_argument("prompt")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.agent, args.prompt))
    except Exception as e:  # a model outage or a bad key: say so in one line, and fail the job
        sys.exit(f"The agent run failed: {type(e).__name__}: {e}")
    if not result:
        sys.exit("The model returned no answer.")
    sys.stdout.reconfigure(encoding="utf-8")
    print(result)
