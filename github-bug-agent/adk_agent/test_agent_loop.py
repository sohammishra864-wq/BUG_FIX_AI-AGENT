"""The agent loop end to end, with a scripted stand-in for the model.

A real MCP server is started without a GitHub token, so every tool answers
CONFIG_ERROR without touching the network. That is enough to prove the wiring:
tool calls travel over MCP, results come back to the model, and write tools
wait for a human. Run: python -m pytest adk_agent
"""
import asyncio
import importlib
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

AGENTS = ("issue_triage", "github_bug_fixer", "contributor_guide")
SERVER = Path(__file__).resolve().parent.parent / "mcp_server" / "main.py"


class Scripted(BaseLlm):
    """Answers with the next scripted part each time it is asked; repeats the last one."""
    steps: list = []
    requests: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.requests.append(llm_request)
        step = self.steps[min(len(self.requests), len(self.steps)) - 1]
        yield LlmResponse(content=types.Content(role="model", parts=step if isinstance(step, list) else [step]))


def call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


@pytest.fixture(scope="module")
def shared():
    """The shared module, pointed at a freshly started MCP server with write tools on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    server = subprocess.Popen([sys.executable, str(SERVER)], env={**env, "PORT": str(port), "ALLOW_WRITES": "true"},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        os.environ["MCP_SERVER_URL"] = f"http://127.0.0.1:{port}/mcp"
        yield importlib.reload(importlib.import_module("shared"))
    finally:
        server.terminate()


def run(agent, prompt="go"):
    """Run one turn. Returns (events as (kind, name, payload) tuples, final text)."""
    async def go():
        runner = InMemoryRunner(agent=agent, app_name="test")
        session = await runner.session_service.create_session(app_name="test", user_id="u")
        seen, text = [], ""
        async for event in runner.run_async(
            user_id="u", session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
        ):
            for part in (event.content.parts if event.content and event.content.parts else []):
                if part.function_call:
                    seen.append(("call", part.function_call.name, dict(part.function_call.args or {})))
                if part.function_response:
                    seen.append(("result", part.function_response.name, str(part.function_response.response)))
                if part.text and event.is_final_response():
                    text = part.text
        await runner.close()
        return seen, text
    return asyncio.run(go())


def test_read_tool_runs_on_the_server_and_its_result_reaches_the_model(shared):
    model = Scripted(model="scripted", steps=[call("maintainer_queue", repo_name="o/r"), types.Part(text="done")])
    shared.MODEL = model
    agent = shared.build_agent("probe", "d", "i", extra_read_tools=("maintainer_queue",))

    seen, text = run(agent)
    assert ("call", "maintainer_queue", {"repo_name": "o/r"}) in seen
    result = next(payload for kind, name, payload in seen if kind == "result" and name == "maintainer_queue")
    assert "CONFIG_ERROR" in result                       # the server really ran the tool
    assert text == "done" and len(model.requests) == 2    # and the model was asked again with the result


def test_write_tool_waits_for_approval_and_does_not_run(shared):
    model = Scripted(model="scripted", steps=[
        call("add_labels", repo_name="o/r", issue_number=1, labels=["bug"]), types.Part(text="labelled")])
    shared.MODEL = model
    agent = shared.build_agent("probe", "d", "i", write_tools=("add_labels",))

    seen, text = run(agent)
    assert any(kind == "call" and name == "adk_request_confirmation" for kind, name, _ in seen)
    result = next(payload for kind, name, payload in seen if kind == "result" and name == "add_labels")
    assert "requires confirmation" in result
    assert "CONFIG_ERROR" not in result                   # the server never saw the call
    assert text == "" and len(model.requests) == 1        # the run stops until a human answers


def test_an_agent_cannot_call_a_tool_it_was_not_given(shared):
    model = Scripted(model="scripted", steps=[
        call("create_fix_pr", repo_name="o/r", issue_number=1, file_path="a", old_code="x", new_code="y", explanation="z"),
        types.Part(text="gave up")])
    shared.MODEL = model
    agent = shared.build_agent("probe", "d", "i")          # read tools only, like contributor_guide

    try:
        seen, _ = run(agent)
    except Exception:                                      # ADK may refuse an unknown tool by raising
        return
    assert not any(kind == "result" and name == "create_fix_pr" and "CONFIG_ERROR" in payload
                   for kind, name, payload in seen)


def test_run_once_returns_the_final_answer_for_every_agent(shared):
    run_once = importlib.import_module("run_once")
    for name in AGENTS:
        shared.MODEL = Scripted(model="scripted", steps=[call("get_issue_details", repo_name="o/r", issue_number=1),
                                                         types.Part(text=f"answer from {name}")])
        importlib.reload(importlib.import_module(f"{name}.agent"))   # rebuild the agent on the scripted model
        assert asyncio.run(run_once.run(name, "Triage issue #1 in o/r")) == f"answer from {name}"


def test_run_once_leaves_the_model_s_thinking_out_of_the_answer(shared):
    run_once = importlib.import_module("run_once")
    shared.MODEL = Scripted(model="scripted", steps=[
        [types.Part(text="private reasoning", thought=True), types.Part(text="the answer")]])
    importlib.reload(importlib.import_module("issue_triage.agent"))
    assert asyncio.run(run_once.run("issue_triage", "go")) == "the answer"


def test_run_once_refuses_to_answer_when_the_tools_are_unreachable(shared, monkeypatch):
    run_once = importlib.import_module("run_once")
    model = Scripted(model="scripted", steps=[types.Part(text="a confident answer about code never read")])
    shared.MODEL = model
    with socket.socket() as s:          # a port with nothing listening
        s.bind(("127.0.0.1", 0))
        monkeypatch.setattr(shared, "MCP_SERVER_URL", f"http://127.0.0.1:{s.getsockname()[1]}/mcp")
    importlib.reload(importlib.import_module("issue_triage.agent"))
    with pytest.raises(Exception):
        asyncio.run(run_once.run("issue_triage", "go"))
    assert model.requests == []         # the model was never asked


def test_each_prompt_only_names_tools_that_agent_has(shared):
    async def server_tools():
        toolset = shared._toolset(None)                    # no filter: everything the server registers
        names = {tool.name for tool in await toolset.get_tools()}
        await toolset.close()
        return names
    all_tools = asyncio.run(server_tools())
    assert {"maintainer_queue", "add_labels", "create_fix_pr"} <= all_tools

    shared.MODEL = Scripted(model="scripted")
    for name in AGENTS:
        agent = importlib.reload(importlib.import_module(f"{name}.agent")).root_agent
        allowed = {tool for toolset in agent.tools for tool in toolset.tool_filter}
        assert allowed <= all_tools, f"{name} is given tools the server does not have: {allowed - all_tools}"
        mentioned = set(re.findall(r"`(\w+)`", agent.instruction)) & all_tools
        own_prompt = set(re.findall(r"`(\w+)`", agent.instruction.replace(shared.COMMON_RULES, ""))) & all_tools
        assert own_prompt <= allowed, f"{name}'s prompt tells it to use tools it lacks: {own_prompt - allowed}"
        assert mentioned, f"{name}'s prompt names no tools at all"
