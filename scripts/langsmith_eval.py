"""LangSmith eval for the ops-triage agent's diagnostic accuracy.

What it does: builds (once) a labeled dataset of past AgeniusDesk n8n failures —
frozen error evidence -> expected root cause + category — then runs a structured
triage over each example and scores it with two evaluators:

  - category_match    : exact match on the failure category (config/auth/code-bug/...)
  - diagnosis_correct : an LLM-as-judge on whether the agent's root-cause diagnosis
                        is consistent with the labeled expected cause

It produces a LangSmith *experiment* (visible in the LangSmith UI with per-example
scores + aggregates) and prints the mean scores locally.

This is an OFFLINE eval: the target reasons over frozen evidence rather than calling
live n8n tools, so it is reproducible and fast — the point is to *measure* the
triage reasoning against ground truth, the LangSmith half of the demo.

Run inside the dashboard container (Anthropic + LangSmith keys are hydrated there):

  docker exec ageniusdesk-dashboard-1 python /app/scripts/langsmith_eval.py
"""

from __future__ import annotations

import os
import sys

# Make `backend` importable when run as a bare script (e.g. docker exec).
if "/app" not in sys.path and os.path.isdir("/app/backend"):
    sys.path.insert(0, "/app")

DATASET_NAME = "ageniusdesk-ops-triage-eval"

# ── Labeled dataset: real AgeniusDesk failure shapes -> expected diagnosis ────
# inputs = the frozen evidence a triager would see; outputs = the ground truth.
EXAMPLES = [
    {
        "inputs": {
            "workflow_name": "Anchor - GEO Citation Probe",
            "node_name": "Format Run Summary",
            "error_type": "SyntaxError",
            "error_message": "SyntaxError: Invalid or unexpected token",
            "evidence": (
                "All upstream nodes succeeded. The failing node is a JavaScript Code node; "
                "the workflow was edited shortly before the failure."
            ),
        },
        "outputs": {
            "category": "code-bug",
            "root_cause": (
                "A JavaScript Code node's script has a syntax error (an illegal or unterminated token), "
                "introduced by a recent edit. Only the summary-formatting step is affected; "
                "the data pipeline is healthy."
            ),
        },
    },
    {
        "inputs": {
            "workflow_name": "Email Assistant 3",
            "node_name": "Haiku 4.5",
            "error_type": "NodeApiError",
            "error_message": "Error in sub-node 'Haiku 4.5'",
            "evidence": (
                "The failing sub-node is an Anthropic LLM node. "
                "The error recurs across several executions with no input-data changes."
            ),
        },
        "outputs": {
            "category": "config",
            "root_cause": (
                "The Anthropic credential on the LLM sub-node is missing, unset, or invalid, "
                "so the model call fails. Fix by setting a valid Anthropic API credential on that node."
            ),
        },
    },
    {
        "inputs": {
            "workflow_name": "CAP POC — Draft (live CAP + Claude)",
            "node_name": "CAP Request",
            "error_type": "AuthenticationError",
            "error_message": "Authorization failed - please check your credentials",
            "evidence": (
                "The failure clusters into tight bursts and repeats; "
                "the request reaches the service but is rejected before processing."
            ),
        },
        "outputs": {
            "category": "auth",
            "root_cause": (
                "The credentials for the CAP service are expired or invalid, so the API rejects the request. "
                "Rotate/re-authenticate the CAP credential."
            ),
        },
    },
    {
        "inputs": {
            "workflow_name": "CAP POC — Draft (live CAP + Claude)",
            "node_name": "CAP Request",
            "error_type": "BadRequest",
            "error_message": "Bad request - please check your parameters",
            "evidence": "The service is reachable and authenticated; it rejects the specific request payload.",
        },
        "outputs": {
            "category": "config",
            "root_cause": (
                "The request parameters/payload sent to the API are malformed or incomplete. "
                "Fix the parameter mapping feeding the request node."
            ),
        },
    },
    {
        "inputs": {
            "workflow_name": "Anchor - Lead Enrichment",
            "node_name": "Enrich",
            "error_type": "ServiceError",
            "error_message": "The service was not able to process your request",
            "evidence": (
                "Authentication succeeds; "
                "the downstream enrichment provider returns a generic processing failure intermittently."
            ),
        },
        "outputs": {
            "category": "external",
            "root_cause": (
                "A downstream third-party enrichment service failed or was temporarily unavailable. "
                "Add retry/backoff and error handling around the external call."
            ),
        },
    },
    {
        "inputs": {
            "workflow_name": "Nightly Sync",
            "node_name": "Postgres Upsert",
            "error_type": "DatabaseError",
            "error_message": "connection refused: could not connect to server",
            "evidence": "The error appears only during the nightly window; the DB host is unreachable at that time.",
        },
        "outputs": {
            "category": "infra",
            "root_cause": (
                "The Postgres host was unreachable (connection refused) during the run window — "
                "a network/availability/infra issue, not a workflow logic bug. "
                "Check DB uptime and network reachability for that window."
            ),
        },
    },
]


def _anthropic_key() -> str:
    for n in ("ANTHROPIC_API_KEY", "ANTHROPIC_KEY"):
        if os.environ.get(n):
            return os.environ[n]
    # Fall back to the app's resolver (env -> secrets store).
    try:
        from backend import state_store
        from backend.config import _resolve_secret_ref

        # The secrets store is in Postgres; without a database it reads data/secrets.json.
        state_store.bind_if_database()
        for n in ("ANTHROPIC_KEY", "ANTHROPIC_API_KEY"):
            v = _resolve_secret_ref(n)
            if v and v != n:
                return v
    except Exception:
        pass
    return ""


EVAL_TRIAGE_PROMPT = """\
You are an on-call automation engineer triaging an n8n workflow failure. You are given
frozen evidence (the error and context). Diagnose the most likely root cause and pick
a single category from: config, auth, code-bug, external, infra.

Be specific and concise. Base the diagnosis on the evidence; do not invent details.
"""

JUDGE_PROMPT = """\
You are grading an automated triage. Given the EXPECTED root cause (ground truth) and
the AGENT's diagnosis, decide whether the agent's diagnosis identifies the same
underlying root cause. Wording may differ; judge the substance. Return correct=true
only if the agent's diagnosis would lead an engineer to the same fix.
"""


def _hydrate() -> None:
    """Populate os.environ from Infisical the way the app does at boot, so a bare
    `docker exec` (which doesn't inherit the running process's in-memory env) still
    sees ANTHROPIC_API_KEY + LANGSMITH_API_KEY."""
    try:
        import asyncio

        from backend.modules.admin import infisical_client as ic

        asyncio.run(ic.hydrate_env(path="/agenius"))
    except Exception as e:
        print(f"(env hydrate skipped: {e})", file=sys.stderr)


def main() -> int:
    _hydrate()
    key = _anthropic_key()
    if not key:
        print("No Anthropic API key in env/secrets; aborting.", file=sys.stderr)
        return 1
    if not os.environ.get("LANGSMITH_API_KEY"):
        print("No LANGSMITH_API_KEY in env; aborting.", file=sys.stderr)
        return 1

    from langchain_anthropic import ChatAnthropic
    from langchain_core.messages import HumanMessage, SystemMessage
    from langsmith import Client
    from langsmith.evaluation import evaluate
    from pydantic import BaseModel, Field

    client = Client()

    # 1. Get-or-create the dataset.
    if not client.has_dataset(dataset_name=DATASET_NAME):
        ds = client.create_dataset(
            DATASET_NAME,
            description="Past AgeniusDesk n8n failures -> expected root cause + category (ops-triage accuracy eval).",
        )
        client.create_examples(
            inputs=[e["inputs"] for e in EXAMPLES],
            outputs=[e["outputs"] for e in EXAMPLES],
            dataset_id=ds.id,
        )
        print(f"Created dataset '{DATASET_NAME}' with {len(EXAMPLES)} examples.")
    else:
        print(f"Dataset '{DATASET_NAME}' already exists; reusing it.")

    # 2. Schemas.
    class TriageResult(BaseModel):
        category: str = Field(description="One of: config, auth, code-bug, external, infra.")
        root_cause: str = Field(description="The most likely root cause, specific and concise.")

    class Judgement(BaseModel):
        correct: bool = Field(description="True if the diagnosis matches the expected root cause in substance.")
        reason: str = Field(default="", description="One-line justification.")

    # Same model, request shape and structured-output method as the fleet's error-triage agent.
    from backend.model_defaults import CLAUDE_FAST
    from backend.modules.langgraph_agent import runner
    from backend.modules.langgraph_agent.agent.structured import structured

    triager = structured(
        ChatAnthropic(**runner.chat_model_kwargs("anthropic", CLAUDE_FAST, 512, key)), TriageResult)
    judge = structured(
        ChatAnthropic(**runner.chat_model_kwargs("anthropic", CLAUDE_FAST, 256, key)), Judgement)

    # 3. Target: structured triage over the frozen evidence.
    def target(inputs: dict) -> dict:
        evidence = (
            f"Workflow: {inputs.get('workflow_name')}\n"
            f"Failing node: {inputs.get('node_name')}\n"
            f"Error type: {inputs.get('error_type')}\n"
            f"Error message: {inputs.get('error_message')}\n"
            f"Context: {inputs.get('evidence')}"
        )
        res = triager.invoke([SystemMessage(content=EVAL_TRIAGE_PROMPT), HumanMessage(content=evidence)])
        return {"category": res.category, "root_cause": res.root_cause}

    # 4. Evaluators.
    def category_match(run, example) -> dict:
        pred = (run.outputs or {}).get("category", "").strip().lower()
        ref = (example.outputs or {}).get("category", "").strip().lower()
        return {"key": "category_match", "score": 1.0 if pred and pred == ref else 0.0}

    def diagnosis_correct(run, example) -> dict:
        pred = (run.outputs or {}).get("root_cause", "")
        ref = (example.outputs or {}).get("root_cause", "")
        j = judge.invoke([
            SystemMessage(content=JUDGE_PROMPT),
            HumanMessage(content=f"EXPECTED root cause:\n{ref}\n\nAGENT diagnosis:\n{pred}"),
        ])
        return {"key": "diagnosis_correct", "score": 1.0 if j.correct else 0.0, "comment": j.reason}

    # 5. Run the experiment.
    print("Running evaluation...")
    results = evaluate(
        target,
        data=DATASET_NAME,
        evaluators=[category_match, diagnosis_correct],
        experiment_prefix="ops-triage-accuracy",
        client=client,
    )

    # 6. Aggregate locally.
    totals: dict[str, list[float]] = {}
    for row in results:
        for er in (row.get("evaluation_results") or {}).get("results", []):
            totals.setdefault(er.key, []).append(float(er.score or 0))
    print("\n=== Results ===")
    for key, scores in totals.items():
        mean = sum(scores) / len(scores) if scores else 0.0
        print(f"  {key}: {mean:.0%}  ({sum(scores):.0f}/{len(scores)})")
    name = getattr(results, "experiment_name", "")
    if name:
        print(f"\nExperiment: {name}")
    print("View it in LangSmith -> Datasets & Experiments ->", DATASET_NAME)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
