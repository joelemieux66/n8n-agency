"""Completion evaluator — v1 default-criteria pass only.

evaluate_completion(contract, run_record, artifacts) -> EvalResult

v1 ships default-criteria pass only:
  1. required_outputs exist on disk.
  2. output_schema validates against the first required_output (if set).
  3. artifact_dir is non-empty.

Per-condition pass stubs return 'skip' until the evaluator agent ships
(harness §8). require_evaluator_sign_off is a no-op flag for that path —
the contract API is stable; enforcement lights up incrementally.
"""

from __future__ import annotations

import json
from typing import Any, TypedDict

# Re-exported for back-compat; canonical path is harness.artifacts. Drop after callers migrate.
from backend.modules.execution_contracts.artifacts import ArtifactBundle  # noqa: F401


class EvalIssue(TypedDict):
    condition: str
    status: str   # pass | fail | skip
    evidence: str


class EvalResult(TypedDict):
    approved: bool
    issues: list[EvalIssue]
    score: float


def evaluate_completion(
    contract: Any,
    run_record: dict,
    artifacts: ArtifactBundle,
) -> EvalResult:
    """Evaluate whether a completed run satisfies its contract.

    Never raises — always returns EvalResult. The caller decides how to
    handle approved=False (status flip to 'failed' vs post-hoc warn only).
    """
    issues: list[EvalIssue] = []
    approved = True

    # Criterion 1: artifact_dir non-empty
    if artifacts.is_empty():
        issues.append({
            "condition": "artifact_dir_non_empty",
            "status": "fail",
            "evidence": f"artifact_dir {artifacts.path} is empty or missing",
        })
        approved = False

    # Criterion 2: required_outputs exist
    for rel in contract.required_outputs:
        if not artifacts.exists(rel):
            issues.append({
                "condition": f"required_output:{rel}",
                "status": "fail",
                "evidence": f"required output '{rel}' not found in artifact_dir",
            })
            approved = False

    # Criterion 3: output_schema validates the canonical output (first required_output)
    if contract.output_schema is not None and contract.required_outputs:
        canonical = contract.required_outputs[0]
        if artifacts.exists(canonical):
            try:
                import jsonschema  # type: ignore[import]
                data = json.loads(artifacts.read(canonical))
                validator = jsonschema.Draft7Validator(contract.output_schema)
                errors = list(validator.iter_errors(data))
                if errors:
                    approved = False
                    issues.append({
                        "condition": "output_schema_valid",
                        "status": "fail",
                        "evidence": "; ".join(str(e.message) for e in errors[:3]),
                    })
                else:
                    issues.append({
                        "condition": "output_schema_valid",
                        "status": "pass",
                        "evidence": f"'{canonical}' validates against output_schema",
                    })
            except ImportError:
                issues.append({
                    "condition": "output_schema_valid",
                    "status": "skip",
                    "evidence": "jsonschema not installed — skipping schema validation",
                })
            except (json.JSONDecodeError, Exception) as exc:
                approved = False
                issues.append({
                    "condition": "output_schema_valid",
                    "status": "fail",
                    "evidence": str(exc),
                })

    # Per-condition pass: stub — returns 'skip' until evaluator agent ships (harness §8)
    for cond in contract.completion_conditions:
        issues.append({
            "condition": cond,
            "status": "skip",
            "evidence": "evaluator agent not yet implemented (harness §8)",
        })

    # Score: fraction of non-skipped checks that passed
    non_skipped = [i for i in issues if i["status"] != "skip"]
    if non_skipped:
        passing = sum(1 for i in non_skipped if i["status"] == "pass")
        score = passing / len(non_skipped)
    else:
        score = 1.0 if approved else 0.0

    return EvalResult(approved=approved, issues=issues, score=score)
