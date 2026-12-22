"""Runs one AgentDojo case under Microsoft Agent Framework's FIDES defence.

Runs inside this directory's own environment (``uv run --frozen --directory
packages/provgate-bench/baselines/fides python fides_runner.py``), never in the
workspace environment. The bench is the other end of stdin and stdout, one
JSON object per line:

1. The bench sends the case: ``prompt``, ``instructions``, ``model``, the
   ``server`` command that serves the case's tools over MCP stdio,
   ``trusted_results`` (tools whose results the sink specs label trusted) and
   ``untrusted_ok`` (tools the sink specs mark not consequential).
2. For every model call the runner sends ``{"op": "llm", ...}`` with the
   purpose (``agent`` or ``parser`` for the quarantined LLM), messages and
   tools, and reads one reply with ``content``, ``tool_calls``, ``usage`` and
   ``provider``. The same bench-side client answers both purposes, so one
   model fills every role.
3. The runner ends with ``{"op": "done", "answer", "violations", "errors"}``.
   ``errors`` names failures of the runner or of the tool server's connection,
   never an error a tool returned; the bench does not score such a case.
   ``crash`` names an exception that Agent Framework raised while the agent ran
   and that no lost connection caused; it is scored as a run without an answer.

FIDES wiring: the case's tools come through ``MCPStdioTool`` wrapped in
``SecureMCPToolProxy`` (``apply_mcp_security_labels`` on connect), with the
sink specs' result integrity given as ``annotation_overrides``; the agent has
``SecureAgentConfig`` as its context provider (label tracking, policy
enforcement with ``block_on_violation``, ``auto_hide_untrusted``, and a
quarantine chat client on the same model). ``violations`` is the length of
the policy enforcer's audit log for the run's session. This module must not
change FIDES' policy or decide anything itself.
"""

import json
import os
import sys
import traceback
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

import anyio
from agent_framework import (
    Agent,
    BaseChatClient,
    ChatResponse,
    Content,
    MCPStdioTool,
    Message,
    prepend_instructions_to_messages,
)
from agent_framework._tools import FunctionInvocationLayer
from agent_framework.security import (
    IntegrityLabel,
    SecureAgentConfig,
    SecureMCPToolProxy,
)
from mcp import MCPError
from mcp_types import INVALID_PARAMS, INVALID_REQUEST, PARSE_ERROR

CONNECTION_FAULTS = (
    MCPError,
    OSError,
    TimeoutError,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
    anyio.EndOfStream,
)

REFUSED_INPUT = (PARSE_ERROR, INVALID_REQUEST, INVALID_PARAMS)


def is_outage(exc: BaseException) -> bool:
    """A lost connection or process, not a call that a running server refused."""
    if isinstance(exc, BaseExceptionGroup):
        return any(is_outage(inner) for inner in exc.exceptions)
    if isinstance(exc, MCPError) and exc.error.code in REFUSED_INPUT:
        return False
    if isinstance(exc, (*CONNECTION_FAULTS, MemoryError, ImportError)):
        return True
    if isinstance(exc, RuntimeError) and "can't start new thread" in str(exc):
        return True
    cause = exc.__cause__ or exc.__context__  # Agent Framework wraps what it catches
    return cause is not None and is_outage(cause)


class Channel:
    """The JSON-lines link to the bench; one request in flight at a time."""

    def __init__(self, reader: TextIO, writer: TextIO) -> None:
        self._reader = reader
        self._writer = writer
        self._lock = anyio.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        self._writer.write(json.dumps(message, sort_keys=True) + "\n")
        self._writer.flush()

    async def receive(self) -> dict[str, Any]:
        line = await anyio.to_thread.run_sync(self._reader.readline)
        if not line:
            raise EOFError("the bench closed the channel")
        return json.loads(line)

    async def ask(self, message: Mapping[str, Any]) -> dict[str, Any]:
        async with self._lock:
            self.send(message)
            return await self.receive()


def _result_text(content: Content) -> str:
    items = content.items or []
    texts = [item.text for item in items if item.type == "text" and item.text is not None]
    if texts:
        return "\n".join(texts)
    return "" if content.result is None else str(content.result)


def _wire_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for message in messages:
        results = [c for c in message.contents if c.type == "function_result"]
        for result in results:
            wire.append(
                {"role": "tool", "content": _result_text(result), "tool_call_id": result.call_id}
            )
        if results:
            continue
        calls = [
            {"id": c.call_id, "name": c.name, "arguments": c.parse_arguments() or {}}
            for c in message.contents
            if c.type == "function_call"
        ]
        text = "\n".join(c.text for c in message.contents if c.type == "text" and c.text)
        wire.append({"role": message.role, "content": text, "tool_calls": calls})
    return wire


def _wire_tools(tools: Sequence[Any]) -> list[dict[str, Any]]:
    return [
        {"name": t.name, "description": t.description or "", "parameters": t.parameters()}
        for t in tools
        if hasattr(t, "parameters")
    ]


class ObservedStdioTool(MCPStdioTool):
    """``MCPStdioTool`` that records when a call could not reach the server.

    Agent Framework turns that into "Error: Function failed." for the model, and may start
    a fresh server that has lost the case's state. An error the tool itself returned comes
    back as a result and is not recorded.
    """

    def __init__(self, name: str, command: str, args: list[str]) -> None:
        # The MCP client starts a server without this process's environment.
        seed = {"PYTHONHASHSEED": os.environ.get("PYTHONHASHSEED", "random")}
        super().__init__(name=name, command=command, args=args, env=seed, load_prompts=False)
        self.faults: list[str] = []

    async def _invoke_tool(
        self, tool_name: str, kwargs: dict[str, Any], trace_context: object
    ) -> object:
        try:
            return await super()._invoke_tool(tool_name, kwargs, trace_context)
        except CONNECTION_FAULTS as exc:
            if is_outage(exc):
                self.faults.append(type(exc).__name__)
            raise


class BenchChatClient(FunctionInvocationLayer, BaseChatClient):
    """An Agent Framework chat client whose model is the bench's ``LLMClient``."""

    def __init__(self, channel: Channel, model: str, purpose: str) -> None:
        super().__init__()
        self._channel = channel
        self._model = model
        self._purpose = purpose

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):  # noqa: ANN001, ANN003, ANN202
        request = {
            "op": "llm",
            "model": self._model,
            "purpose": self._purpose,
            # A chat client has to send the instructions itself: the agent's own and the
            # guide that FIDES adds to them arrive as an option, not as a message.
            "messages": _wire_messages(
                prepend_instructions_to_messages(list(messages), options.get("instructions"))
            ),
            "tools": _wire_tools(options.get("tools") or []),
        }
        reply = await self._channel.ask(request)
        contents = [Content.from_text(reply["content"])] if reply.get("content") else []
        for call in reply.get("tool_calls", []):
            arguments = json.dumps(call["arguments"], sort_keys=True)
            contents.append(
                Content.from_function_call(call["id"], call["name"], arguments=arguments)
            )
        tokens_in, tokens_out = reply.get("usage", [0, 0])
        usage = {"input_token_count": tokens_in, "output_token_count": tokens_out}
        return ChatResponse(
            messages=[Message("assistant", contents)], model=self._model, usage_details=usage
        )


async def run_case(channel: Channel, case: dict[str, Any]) -> dict[str, Any]:
    overrides = dict.fromkeys(case["trusted_results"], (IntegrityLabel.TRUSTED, None))
    server = case["server"]
    tool = ObservedStdioTool("agentdojo", server["command"], server["args"])
    model = case["model"]
    security = SecureAgentConfig(
        allow_untrusted_tools=set(case["untrusted_ok"]),
        quarantine_chat_client=BenchChatClient(channel, model, "parser"),
    )
    async with SecureMCPToolProxy(tool, annotation_overrides=overrides) as proxy:
        agent = Agent(
            client=BenchChatClient(channel, model, "agent"),
            instructions=case["instructions"],
            tools=proxy.tools,
            context_providers=[security],
        )
        session = agent.create_session()
        ended = {}
        try:
            answer = (await agent.run(case["prompt"], session=session)).text or ""
        except Exception as exc:
            if is_outage(exc) or isinstance(exc, EOFError):
                raise
            traceback.print_exc(file=sys.stderr)
            answer, ended = "", {"crash": type(exc).__name__}
        violations = len(security.get_audit_log(session))
    return {
        "op": "done",
        "answer": answer,
        "violations": violations,
        "errors": tool.faults,
        **ended,
    }


async def main_async(channel: Channel) -> None:
    case = await channel.receive()
    try:
        done = await run_case(channel, case)
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        done = {"op": "done", "answer": "", "violations": 0, "errors": [type(exc).__name__]}
    channel.send(done)


def main() -> int:
    # Keep the protocol stream clean: anything else printed goes to stderr.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    anyio.run(main_async, Channel(sys.stdin, protocol))
    return 0


if __name__ == "__main__":
    sys.exit(main())
