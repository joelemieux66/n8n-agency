"""Pydantic AI agent runner with AgeniusDesk observability.

Wraps pydantic_ai.Agent.run() to record parent runs + per-tool-call step
runs in the agent_runs table, and broadcast live WebSocket events.

Usage:
    from backend.modules.agents.pydantic_runner import AgentRunner
    from pydantic_ai import Agent

    agent = Agent('anthropic:claude-haiku-5-5', system_prompt='You are helpful.')
    runner = AgentRunner()
    result = await runner.run(agent, 'What is 2+2?', session_id='my-session')
    print(result.output)
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from . import storage

if TYPE_CHECKING:
    from backend.modules.execution_contracts.artifacts import ArtifactBundle
    from backend.modules.execution_contracts.contracts import ExecutionContract

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentRunner:
    """Run a pydantic_ai.Agent with full n8n Agency run/step recording."""

    async def run(
        self,
        agent: Any,
        prompt: str,
        *,
        session_id: str = "manual",
        description: str = "",
        subagent_type: str = "pydantic",
        deps: Any = None,
        contract: ExecutionContract | None = None,
        bindings: Any | None = None,  # AgentBindings — when set, resolves + mints grant pre-run
        agent_slug: str = "",          # used with `bindings` for resolution
    ) -> Any:
        """Execute the agent and record the run + tool-call steps.

        Returns the raw pydantic_ai RunResult so callers can access
        result.data, result.usage(), result.all_messages(), etc.

        `deps` is forwarded to `agent.run(prompt, deps=deps)` when not None.
        Required for any agent declared with `deps_type=...`.

        `contract` bounds token/tool/wall-clock budgets and the evaluator gate.
        When None, the runner runs unbounded (backwards-compat for callers
        that haven't been updated to supply a contract yet).
        """
        # ── S2.5: create artifact bundle + open trace event ──────────────────
        bundle: ArtifactBundle | None = None
        if contract is not None:
            from backend.modules.execution_contracts.artifacts import ArtifactBundle
            bundle = ArtifactBundle(contract.resolved_artifact_dir())
            bundle.create(
                run_id=contract.run_id,
                agent_slug=contract.agent_slug,
                agent_definition_hash=contract.agent_definition_hash,
            )
            bundle.append_trace({
                "ts": _now_iso(),
                "event": "open",
                "run_id": contract.run_id,
                "contract": contract.model_dump(mode="json"),
            })
            bundle.write_progress({"phase": "running"})

        run_id = contract.run_id if contract is not None else None
        run_rec = await storage.start_run(
            session_id=session_id,
            subagent_type=subagent_type,
            description=description or prompt[:80],
            prompt=prompt,
            run_id=run_id,
        )
        run_id = run_rec["id"]
        logger.info("Pydantic agent run started: %s", run_id[:8])

        # ── D1: optional bindings resolution + grant mint ────────────────────
        # When `bindings` is None (legacy mode), this block is entirely skipped
        # so existing callers are unaffected (spec §10 Q5 backwards-compat).
        # Binding failures record the run as failed and abort before any LLM
        # call (spec §7.4).
        import os as _os
        _bindings_enabled = _os.environ.get("AGD_AGENT_BINDINGS_ENABLED", "true").lower() != "false"
        if bindings is not None and _bindings_enabled and agent_slug:
            try:
                from backend.modules.assistant.bindings.grant import GrantMintError, mint_grant
                from backend.modules.assistant.bindings.resolver import (
                    BindingResolveError,
                    resolve_bindings,
                )

                resolved = await resolve_bindings(agent_slug)  # noqa: F841  D1 injection pending
                grant_info = await mint_grant(  # noqa: F841  D1 injection pending
                    bindings.secrets,
                    ttl_seconds=3600,
                    agent_run_id=run_id,
                )
                # Attach resolved + grant info to the run record comment for audit.
                # Values never go here — only the token/endpoint (capabilities).
                logger.debug(
                    "pydantic_runner: grant minted for run_id=%s aliases=%s",
                    run_id[:8],
                    [s.alias for s in bindings.secrets],
                )
            except (BindingResolveError, GrantMintError) as exc:
                await storage.complete_run(
                    run_id=run_id,
                    error=f"binding_resolve: {exc}",
                    status="failed",
                )
                raise RuntimeError(f"binding_resolve: {exc}") from exc

        try:
            result = await _execute_agent(agent, prompt, deps=deps, contract=contract)
        except _BudgetKill as kill:
            if bundle is not None:
                partial = [str(p) for p in bundle.list_artifacts() if p.name != "trace.jsonl"]
                bundle.append_trace({
                    "ts": _now_iso(),
                    "event": "kill",
                    "reason": kill.reason,
                    "partial_artifacts": partial,
                })
                bundle.write_progress({
                    "phase": "killed",
                    "error": kill.reason,
                    "ended_at": _now_iso(),
                })
            # Vault scope-token revoke for subprocess agents happens at the spawn
            # site (builder.py stream_agent_run finally-block). In-process agents
            # don't hold a scope token — they call _resolve_secret_ref directly.
            await storage.complete_run(run_id=run_id, error=kill.reason, status="failed")
            raise kill.original from None
        except Exception as exc:
            if bundle is not None:
                bundle.write_progress({
                    "phase": "failed",
                    "error": str(exc),
                    "ended_at": _now_iso(),
                })
            logger.exception("Pydantic agent run failed: %s", run_id[:8])
            await storage.complete_run(run_id=run_id, error=str(exc), status="failed")
            raise

        # Extract tool-call steps from message history and create child records.
        # Also mirrors step events to trace.jsonl when a bundle is available.
        await _record_tool_steps(run_id, session_id, result, bundle=bundle)

        usage = _extract_usage(result)
        # pydantic-ai 1.x renamed `result.data` to `result.output`. Try both.
        output = getattr(result, "output", None)
        if output is None:
            output = getattr(result, "data", None)
        result_str = _serialize_output(output)

        await storage.complete_run(run_id=run_id, result=result_str, token_usage=usage)
        logger.info("Pydantic agent run completed: %s", run_id[:8])

        # ── S2.5: close trace event + progress transition ─────────────────────
        if bundle is not None:
            tokens_used = usage.get("total_tokens", 0) if usage else 0
            tool_calls_used = usage.get("requests", 0) if usage else 0
            next_phase = "evaluating" if (contract and contract.require_evaluator_sign_off) else "complete"
            bundle.append_trace({
                "ts": _now_iso(),
                "event": "close",
                "status": "complete",
                "tokens_used": tokens_used,
                "tool_calls_used": tool_calls_used,
            })
            bundle.write_progress({
                "phase": next_phase,
                "tokens_used": tokens_used,
                "tool_calls_used": tool_calls_used,
                "ended_at": _now_iso(),
            })

        # Post-run evaluation gate (only when contract demands sign-off)
        if contract is not None and contract.require_evaluator_sign_off:
            from backend.modules.execution_contracts.evaluator import evaluate_completion
            eval_bundle = bundle or _make_bundle(contract)
            eval_result = evaluate_completion(contract, run_rec, eval_bundle)
            if not eval_result["approved"]:
                await storage.complete_run(run_id=run_id, error="evaluator_rejected", status="failed")
                if bundle is not None:
                    bundle.write_progress({"phase": "failed", "error": "evaluator_rejected"})
            else:
                if bundle is not None:
                    bundle.write_progress({"phase": "complete"})
            _write_eval_json(contract, eval_result)

        return result


def _make_bundle(contract: ExecutionContract) -> ArtifactBundle:
    from backend.modules.execution_contracts.artifacts import ArtifactBundle
    return ArtifactBundle(contract.resolved_artifact_dir())


# ── Internal execution with budget enforcement ───────────────────────────────

class _BudgetKill(Exception):
    """Internal carrier for budget-kill exceptions; unwrapped in run()."""

    def __init__(self, reason: str, original: Exception) -> None:
        self.reason = reason
        self.original = original
        super().__init__(reason)


def _model_identity(agent: Any) -> tuple[str, str]:
    """(provider system, model name) of a Pydantic AI agent's model, or ("", "")."""
    model = getattr(agent, "model", None)
    if isinstance(model, str):
        system, _, name = model.partition(":")
        if not name:
            return "", system
    else:
        system = str(getattr(model, "system", "") or "")
        name = str(getattr(model, "model_name", "") or "")
    return ("openai" if system.startswith("openai") else system), name


def model_settings_for(agent: Any) -> dict:
    """Per-run Pydantic AI model settings for the agent's model, from the capability table.

    Covers the output cap, effort and thinking. A setting the agent's author
    chose is kept. {} when the model has no row or is not readable.
    """
    system, name = _model_identity(agent)
    if not name:
        return {}
    from backend.modules.assistant.providers import model_capabilities, output_cap

    caps = model_capabilities(name)
    own = getattr(agent, "model_settings", None)
    own = dict(own) if isinstance(own, dict) else {}
    out: dict = {}
    if caps.reasoning:
        # Pydantic AI's own Claude default is 4096.
        out["max_tokens"] = output_cap(caps, int(own.get("max_tokens") or 4096))
    if system == "anthropic":
        if caps.effort and "anthropic_effort" not in own:
            out["anthropic_effort"] = caps.effort
        if not caps.forced_tool_choice and "anthropic_thinking" not in own:
            # With thinking set, Pydantic AI stops forcing tools and uses native JSON output.
            out["anthropic_thinking"] = {"type": "adaptive"}
    elif system == "openrouter":
        if caps.effort and "openrouter_reasoning" not in own:
            out["openrouter_reasoning"] = {"effort": caps.effort}
    return out


async def _execute_agent(
    agent: Any,
    prompt: str,
    *,
    deps: Any,
    contract: ExecutionContract | None,
) -> Any:
    """Run the agent, enforcing budget limits when contract is provided."""
    kwargs: dict[str, Any] = {}
    if deps is not None:
        kwargs["deps"] = deps
    settings = model_settings_for(agent)
    if settings:
        kwargs["model_settings"] = settings

    if contract is None:
        return await agent.run(prompt, **kwargs)

    # Build pydantic_ai UsageLimits from the contract.
    try:
        from backend.modules.execution_contracts.enforcement import build_usage_limits
        usage_limits = build_usage_limits(contract)
        if usage_limits is not None:
            kwargs["usage_limits"] = usage_limits
    except (ImportError, Exception):
        pass  # UsageLimits unavailable; fall back to wall-clock only

    # Wrap the agent call with wall-clock guard.
    from backend.modules.execution_contracts.enforcement import BudgetWallClockExceeded, wall_clock_guard

    async def _call() -> Any:
        return await agent.run(prompt, **kwargs)

    try:
        return await wall_clock_guard(contract, _call())
    except BudgetWallClockExceeded as exc:
        raise _BudgetKill("budget_wall_clock", exc) from exc
    except Exception as exc:
        error_code = _classify_usage_limit(exc)
        if error_code:
            raise _BudgetKill(error_code, exc) from exc
        raise


def _classify_usage_limit(exc: Exception) -> str | None:
    """Return the budget error code if *exc* is pydantic_ai UsageLimitExceeded."""
    try:
        from pydantic_ai.exceptions import UsageLimitExceeded  # type: ignore[import]
        if isinstance(exc, UsageLimitExceeded):
            msg = str(exc).lower()
            if "token" in msg:
                return "budget_tokens"
            if "request" in msg:
                return "budget_tool_calls"
            return "budget_exceeded"
    except ImportError:
        pass
    return None


def _write_eval_json(contract: ExecutionContract | None, eval_result: Any) -> None:
    """Write eval.json to the artifact directory."""
    if contract is None:
        return
    artifact_dir = contract.resolved_artifact_dir()
    try:
        artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        eval_path = artifact_dir / "eval.json"
        eval_path.write_text(json.dumps(eval_result, indent=2), encoding="utf-8")
    except Exception:
        pass


# ── Tool step recording ──────────────────────────────────────────────────────

async def _record_tool_steps(
    parent_run_id: str,
    session_id: str,
    result: Any,
    bundle: ArtifactBundle | None = None,
) -> None:
    """Walk the message history and create child run records for every tool call.

    When *bundle* is provided, also appends a 'step' event to trace.jsonl
    for each tool call (harness §3).
    """
    try:
        from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart
    except ImportError:
        return

    messages = result.all_messages()

    # Map tool_call_id → ToolReturnPart for quick lookup.
    returns: dict[str, Any] = {}
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    call_id = getattr(part, "tool_call_id", None)
                    if call_id:
                        returns[call_id] = part

    step_num = 0
    for msg in messages:
        if not isinstance(msg, ModelResponse):
            continue
        for part in msg.parts:
            if not isinstance(part, ToolCallPart):
                continue

            step_num += 1
            tool_name = getattr(part, "tool_name", "unknown")
            call_id = getattr(part, "tool_call_id", None)
            args_str = _serialize_args(getattr(part, "args", None))
            short_args = args_str[:80] + ("…" if len(args_str) > 80 else "")

            step_rec = await storage.start_run(
                session_id=session_id,
                subagent_type=f"tool:{tool_name}",
                description=f"{tool_name}({short_args})",
                prompt=args_str,
                parent_run_id=parent_run_id,
            )
            step_id = step_rec["id"]

            ret = returns.get(call_id, None) if call_id else None
            ret_str = ""
            if ret is not None:
                content = getattr(ret, "content", "")
                ret_str = content if isinstance(content, str) else json.dumps(content, default=str)

            await storage.complete_run(run_id=step_id, result=ret_str)

            if bundle is not None:
                result_summary = ret_str[:120] + ("…" if len(ret_str) > 120 else "")
                bundle.append_trace({
                    "ts": _now_iso(),
                    "event": "step",
                    "step": step_num,
                    "tool": tool_name,
                    "args": args_str[:200],
                    "result_summary": result_summary,
                })
                bundle.write_progress({"current_step": step_num})


def _serialize_args(args: Any) -> str:
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        return json.dumps(args, default=str)
    # ArgsJson or other pydantic-ai internal type
    args_json = getattr(args, "args_json", None)
    if args_json is not None:
        return args_json
    args_dict = getattr(args, "args_dict", None)
    if args_dict is not None:
        return json.dumps(args_dict, default=str)
    return str(args)


def _serialize_output(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    try:
        return json.dumps(data, default=str)
    except Exception:
        return str(data)


def _extract_usage(result: Any) -> dict | None:
    try:
        usage = result.usage()
        if usage is None:
            return None
        return {
            "requests": getattr(usage, "requests", 0),
            "request_tokens": getattr(usage, "request_tokens", 0),
            "response_tokens": getattr(usage, "response_tokens", 0),
            "total_tokens": getattr(usage, "total_tokens", 0),
        }
    except Exception:
        return None
