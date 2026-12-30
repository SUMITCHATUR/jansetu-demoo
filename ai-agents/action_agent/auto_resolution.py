from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from observability import observation
from policy_agent.schemas import PolicyDecisionOutput, PolicyEvaluationInput

from .tools import ALLOWED_STATUS_TRANSITIONS


SIMULATED_ROUTINE_ACTION_ID = "demo.routine-resolution.v1"
SIMULATED_ROUTINE_CATEGORY_ID = "C001"
SIMULATED_ROUTINE_SCENARIO_KEY = "phase-h-routine-potholes-v2"
SIMULATED_ROUTINE_SCENARIO_KEYS = frozenset(
    {"phase-h-routine-potholes-v2", "phase-h-routine-potholes-v3"}
)
SIMULATED_ROUTINE_ACTIONS = frozenset({SIMULATED_ROUTINE_ACTION_ID})


class AutoResolutionEligibility(BaseModel):
    status: Literal["ELIGIBLE", "INELIGIBLE"]
    reason_codes: list[str] = Field(default_factory=list)
    route_to_human_review: bool = True
    action_id: str | None = None
    category_id: str | None = None
    department_id: str | None = None
    category_policy_source: str | None = None
    category_policy_version: str | None = None
    classification: Literal["SIMULATED_DEMO"] = "SIMULATED_DEMO"


class SimulatedResolutionReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grievance_id: str
    action_id: str
    classification: Literal["SIMULATED_DEMO"]
    action_result: Literal["SIMULATED_COMPLETION"]
    receipt_reference: str
    physical_work_performed: Literal[False] = False


class AutoResolutionExecutionResult(BaseModel):
    status: Literal["RESOLVED", "INELIGIBLE", "FAILED"]
    eligibility: AutoResolutionEligibility
    action_execution_id: int | None = None
    evidence_id: int | None = None
    receipt_reference: str | None = None
    notification_status: str | None = None
    idempotent_reuse: bool = False


class SimulatedRoutineResolutionAction:
    """Local-only deterministic demo action; it performs no external operation."""

    @staticmethod
    def receipt_reference(grievance_id: str, idempotency_reference: str) -> str:
        digest = sha256(
            f"{grievance_id}:{SIMULATED_ROUTINE_ACTION_ID}:{idempotency_reference}".encode(
                "utf-8"
            )
        ).hexdigest()[:20]
        return f"SIM-RES-{digest}"

    def execute(
        self,
        *,
        grievance_id: str,
        idempotency_reference: str,
    ) -> SimulatedResolutionReceipt:
        return SimulatedResolutionReceipt(
            grievance_id=grievance_id,
            action_id=SIMULATED_ROUTINE_ACTION_ID,
            classification="SIMULATED_DEMO",
            action_result="SIMULATED_COMPLETION",
            receipt_reference=self.receipt_reference(
                grievance_id,
                idempotency_reference,
            ),
            physical_work_performed=False,
        )


def assess_auto_resolution_eligibility(
    *,
    grievance: Any,
    policy_input: PolicyEvaluationInput,
    decision: PolicyDecisionOutput,
    confirmation_consumed: bool,
    duplicate_status: str | None,
    duplicate_candidate_count: int | None,
    synthetic: bool,
    category_policy_source: str | None,
    category_policy_version: str | None,
    action_id: str = SIMULATED_ROUTINE_ACTION_ID,
) -> AutoResolutionEligibility:
    if not decision.auto_resolution_allowed:
        return AutoResolutionEligibility(
            status="INELIGIBLE",
            reason_codes=["CATEGORY_NOT_OPTED_IN"],
            route_to_human_review=False,
            action_id=action_id,
            category_id=decision.category_id,
            department_id=decision.department_id,
            category_policy_source=category_policy_source,
            category_policy_version=category_policy_version,
        )

    reasons: list[str] = []
    if decision.policy_status != "APPROVED" or decision.requires_human_review:
        reasons.append("POLICY_NOT_APPROVED")
    if decision.is_sensitive is not False or policy_input.is_sensitive is not False:
        reasons.append("SENSITIVE_CASE")
    if decision.identity_hiding_required is not False:
        reasons.append("IDENTITY_HIDING_REQUIRED")
    if grievance.sensitive is not False or grievance.identity_hiding_required is not False:
        reasons.append("GRIEVANCE_SAFETY_FLAGS_NOT_EXPLICITLY_SAFE")
    if grievance.requires_human_review:
        reasons.append("HUMAN_REVIEW_ALREADY_REQUIRED")
    if not confirmation_consumed or not policy_input.citizen_confirmed:
        reasons.append("CITIZEN_CONFIRMATION_NOT_CONSUMED")
    if not (
        (policy_input.original_complaint or "").strip()
        and (policy_input.problem or "").strip()
        and (policy_input.location or "").strip()
        and (policy_input.citizen_category or "").strip()
    ):
        reasons.append("INCOMPLETE_COMPLAINT_OR_ACTION_INPUT")
    if (
        decision.match_assurance != "UNIQUE_EXPLICIT_CITIZEN_CATEGORY"
        or not decision.category_id
        or not decision.department_id
        or not decision.department_assigned
    ):
        reasons.append("CATEGORY_OR_DEPARTMENT_NOT_UNAMBIGUOUS")
    evidence_text = " ".join(decision.policy_evidence).casefold()
    jurisdiction_verified = (
        "verified_jurisdiction:" in evidence_text
        or "matches configured jurisdiction" in evidence_text
        or "falls within configured jurisdiction" in evidence_text
    )
    directory_verified = "department directory mapping verified" in evidence_text
    if not jurisdiction_verified or not directory_verified:
        reasons.append("JURISDICTION_OR_DIRECTORY_NOT_VERIFIED")
    if (
        duplicate_status != "NO_DUPLICATE_FOUND"
        or duplicate_candidate_count != 0
    ):
        reasons.append("DUPLICATE_CHECK_NOT_EXPLICITLY_CLEAR")
    if any(
        "multiple distinct departments" in item.casefold()
        or "multiple distinct issues" in item.casefold()
        for item in decision.policy_evidence
    ):
        reasons.append("MULTIPLE_DEPARTMENT_OR_CONFLICTING_ISSUES")
    if not category_policy_source or not category_policy_version:
        reasons.append("CATEGORY_POLICY_PROVENANCE_UNAVAILABLE")
    if action_id not in SIMULATED_ROUTINE_ACTIONS:
        reasons.append("ACTION_NOT_ALLOWLISTED")
    if (
        not synthetic
        or grievance.data_origin != "SYNTHETIC_DEMO"
        or grievance.demo_scenario_key not in SIMULATED_ROUTINE_SCENARIO_KEYS
        or decision.category_id != SIMULATED_ROUTINE_CATEGORY_ID
    ):
        reasons.append("OUTSIDE_NARROW_SYNTHETIC_ROUTINE_SCENARIO")
    if grievance.status != "Registered":
        reasons.append("GRIEVANCE_NOT_IN_INITIAL_REGISTERED_STATE")

    if reasons:
        return AutoResolutionEligibility(
            status="INELIGIBLE",
            reason_codes=reasons,
            route_to_human_review=True,
            action_id=action_id,
            category_id=decision.category_id,
            department_id=decision.department_id,
            category_policy_source=category_policy_source,
            category_policy_version=category_policy_version,
        )

    return AutoResolutionEligibility(
        status="ELIGIBLE",
        reason_codes=["ALL_SIMULATED_DEMO_GATES_PASSED"],
        route_to_human_review=False,
        action_id=action_id,
        category_id=decision.category_id,
        department_id=decision.department_id,
        category_policy_source=category_policy_source,
        category_policy_version=category_policy_version,
    )


def _advance_status(
    db: Any,
    grievance: Any,
    models_module: Any,
    new_status: str,
    note: str,
) -> None:
    allowed = ALLOWED_STATUS_TRANSITIONS.get(grievance.status, set())
    if new_status not in allowed:
        raise AutoResolutionFailure("INVALID_AUTO_RESOLUTION_STATUS_TRANSITION")

    old_status = grievance.status
    grievance.status = new_status
    db.add(
        models_module.StatusHistory(
            grievance_pk=grievance.id,
            old_status=old_status,
            new_status=new_status,
            changed_by="AI_SYSTEM",
            note=note,
        )
    )


class AutoResolutionFailure(Exception):
    pass


def execute_simulated_auto_resolution(
    db: Any,
    grievance: Any,
    models_module: Any,
    *,
    policy_input: PolicyEvaluationInput,
    decision: PolicyDecisionOutput,
    confirmation_consumed: bool,
    duplicate_status: str | None,
    duplicate_candidate_count: int | None,
    synthetic: bool,
    category_policy_source: str | None,
    category_policy_version: str | None,
) -> AutoResolutionExecutionResult:
    grievance_id = grievance.grievance_id
    action_idempotency = (
        f"{grievance_id}:simulated-auto-resolution:{SIMULATED_ROUTINE_ACTION_ID}:v1"
    )
    existing_action = (
        db.query(models_module.ActionExecution)
        .filter(
            models_module.ActionExecution.idempotency_key == action_idempotency
        )
        .first()
    )
    existing_evidence = (
        db.query(models_module.AutoResolutionEvidence)
        .filter(
            models_module.AutoResolutionEvidence.idempotency_reference
            == action_idempotency
        )
        .first()
    )
    if existing_action is not None:
        if (
            existing_action.status == "SUCCESS"
            and existing_evidence is not None
            and grievance.status == "Resolved"
        ):
            completed = AutoResolutionEligibility(
                status="ELIGIBLE",
                reason_codes=["IDEMPOTENT_PRIOR_COMPLETION"],
                route_to_human_review=False,
                action_id=SIMULATED_ROUTINE_ACTION_ID,
                category_id=getattr(grievance, "category_id", None),
                category_policy_source=existing_evidence.category_policy_source,
                category_policy_version=existing_evidence.category_policy_version,
            )
            return AutoResolutionExecutionResult(
                status="RESOLVED",
                eligibility=completed,
                action_execution_id=existing_action.id,
                evidence_id=existing_evidence.id,
                receipt_reference=existing_evidence.receipt_reference,
                idempotent_reuse=True,
            )
        prior_attempt = AutoResolutionEligibility(
            status="INELIGIBLE",
            reason_codes=["PRIOR_AUTO_RESOLUTION_ATTEMPT_REQUIRES_REVIEW"],
            route_to_human_review=True,
            action_id=SIMULATED_ROUTINE_ACTION_ID,
            category_id=getattr(grievance, "category_id", None),
            category_policy_source=(
                existing_evidence.category_policy_source
                if existing_evidence is not None
                else category_policy_source
            ),
            category_policy_version=(
                existing_evidence.category_policy_version
                if existing_evidence is not None
                else category_policy_version
            ),
        )
        return AutoResolutionExecutionResult(
            status="INELIGIBLE",
            eligibility=prior_attempt,
            action_execution_id=existing_action.id,
            evidence_id=existing_evidence.id if existing_evidence else None,
            receipt_reference=(
                existing_evidence.receipt_reference if existing_evidence else None
            ),
        )

    with observation(
        "Controlled Auto-Resolution Eligibility",
        as_type="tool",
        controlled_auto_resolution=True,
        metadata={"actor": "AI_SYSTEM", "classification": "SIMULATED_DEMO"},
    ) as eligibility_observation:
        eligibility = assess_auto_resolution_eligibility(
            grievance=grievance,
            policy_input=policy_input,
            decision=decision,
            confirmation_consumed=confirmation_consumed,
            duplicate_status=duplicate_status,
            duplicate_candidate_count=duplicate_candidate_count,
            synthetic=synthetic,
            category_policy_source=category_policy_source,
            category_policy_version=category_policy_version,
        )
        eligibility_observation.update(
            metadata={
                "eligibility": eligibility.status,
                "reason_codes": eligibility.reason_codes,
                "category_policy_version": eligibility.category_policy_version,
            }
        )
    if eligibility.status != "ELIGIBLE":
        return AutoResolutionExecutionResult(
            status="INELIGIBLE",
            eligibility=eligibility,
        )

    action = SimulatedRoutineResolutionAction()
    try:
        with db.begin_nested():
            action_row = models_module.ActionExecution(
                idempotency_key=action_idempotency,
                grievance_id=grievance_id,
                action_name=SIMULATED_ROUTINE_ACTION_ID,
                actor="AI_SYSTEM",
                status="RUNNING",
                attempt_count=1,
                details=(
                    "SIMULATED_DEMO only; no external operation or physical work "
                    "is performed."
                ),
            )
            db.add(action_row)
            db.flush()

            _advance_status(
                db,
                grievance,
                models_module,
                "Assigned",
                "SIMULATED_DEMO: automated routing for the isolated routine scenario.",
            )
            _advance_status(
                db,
                grievance,
                models_module,
                "In Progress",
                "SIMULATED_DEMO: local simulated action started; no physical work performed.",
            )

            with observation(
                "Simulated Action Execution",
                as_type="tool",
                controlled_auto_resolution=True,
                metadata={
                    "actor": "AI_SYSTEM",
                    "classification": "SIMULATED_DEMO",
                },
            ) as action_observation:
                receipt = action.execute(
                    grievance_id=grievance_id,
                    idempotency_reference=action_idempotency,
                )
                expected_receipt = SimulatedRoutineResolutionAction.receipt_reference(
                    grievance_id,
                    action_idempotency,
                )
                if (
                    receipt.grievance_id != grievance_id
                    or receipt.action_id != SIMULATED_ROUTINE_ACTION_ID
                    or receipt.classification != "SIMULATED_DEMO"
                    or receipt.action_result != "SIMULATED_COMPLETION"
                    or receipt.physical_work_performed is not False
                    or receipt.receipt_reference != expected_receipt
                ):
                    action_observation.update(
                        error_code="SIMULATED_ACTION_RECEIPT_INVALID"
                    )
                    raise AutoResolutionFailure("SIMULATED_ACTION_RECEIPT_INVALID")
                action_observation.update(
                    metadata={
                        "action_result": {
                            "action_id": SIMULATED_ROUTINE_ACTION_ID,
                            "result": "SIMULATED_COMPLETION",
                            "physical_work_performed": False,
                        },
                        "receipt_reference": receipt.receipt_reference,
                    }
                )

            action_row.status = "SUCCESS"
            action_row.details = (
                "SIMULATED_DEMO action completed locally; no external operation "
                "or physical work occurred."
            )
            db.flush()

            evidence = models_module.AutoResolutionEvidence(
                grievance_id=grievance_id,
                action_execution_id=action_row.id,
                evidence_type="SIMULATED_ACTION_RECEIPT",
                classification=receipt.classification,
                receipt_reference=receipt.receipt_reference,
                action_result={
                    "action_id": receipt.action_id,
                    "result": receipt.action_result,
                    "physical_work_performed": False,
                },
                actor="AI_SYSTEM",
                category_policy_source=eligibility.category_policy_source,
                category_policy_version=eligibility.category_policy_version,
                idempotency_reference=action_idempotency,
            )
            db.add(evidence)
            db.flush()
            with observation(
                "Resolution Evidence Validation",
                as_type="tool",
                controlled_auto_resolution=True,
                metadata={"actor": "AI_SYSTEM"},
            ) as evidence_observation:
                persisted_evidence = (
                    db.query(models_module.AutoResolutionEvidence)
                    .filter(
                        models_module.AutoResolutionEvidence.id == evidence.id,
                        models_module.AutoResolutionEvidence.grievance_id
                        == grievance_id,
                        models_module.AutoResolutionEvidence.action_execution_id
                        == action_row.id,
                        models_module.AutoResolutionEvidence.classification
                        == "SIMULATED_DEMO",
                        models_module.AutoResolutionEvidence.receipt_reference
                        == receipt.receipt_reference,
                        models_module.AutoResolutionEvidence.actor == "AI_SYSTEM",
                        models_module.AutoResolutionEvidence.category_policy_source
                        == eligibility.category_policy_source,
                        models_module.AutoResolutionEvidence.category_policy_version
                        == eligibility.category_policy_version,
                        models_module.AutoResolutionEvidence.idempotency_reference
                        == action_idempotency,
                    )
                    .one_or_none()
                )
                if persisted_evidence is None:
                    evidence_observation.update(
                        error_code="RESOLUTION_EVIDENCE_NOT_PERSISTED"
                    )
                    raise AutoResolutionFailure(
                        "RESOLUTION_EVIDENCE_NOT_PERSISTED"
                    )
                evidence_observation.update(
                    metadata={
                        "classification": "SIMULATED_DEMO",
                        "evidence_id": evidence.id,
                        "receipt_reference": receipt.receipt_reference,
                    }
                )

            _advance_status(
                db,
                grievance,
                models_module,
                "Resolved",
                (
                    "SIMULATED_DEMO only; no physical repair or real service was "
                    f"performed. Receipt: {receipt.receipt_reference}"
                ),
            )
            grievance.requires_human_review = False
            grievance.review_reason = None

            db.add(
                models_module.AuditLog(
                    action="AI_AUTO_RESOLUTION_COMPLETED",
                    entity_type="grievance",
                    entity_id=grievance_id,
                    performed_by="AI_SYSTEM",
                    details=(
                        f"classification=SIMULATED_DEMO; action_id={receipt.action_id}; "
                        f"category_id={decision.category_id}; "
                        f"category_policy_source={eligibility.category_policy_source}; "
                        f"category_policy_version={eligibility.category_policy_version}; "
                        f"evidence_id={evidence.id}; "
                        f"receipt_reference={receipt.receipt_reference}; "
                        "physical_work_performed=false"
                    ),
                    status="SUCCESS",
                )
            )
            db.flush()

            from sla_monitoring import evaluate_sla_grievance

            sla_status = evaluate_sla_grievance(
                db,
                grievance,
                datetime.now(timezone.utc),
            )
            if sla_status != "RESOLVED":
                raise AutoResolutionFailure("RESOLVED_SLA_STATE_NOT_CONFIRMED")

            from .tools import create_notification

            with observation(
                "Notification Dispatch",
                as_type="tool",
                controlled_auto_resolution=True,
                metadata={"actor": "AI_SYSTEM"},
            ) as notification_observation:
                notification = create_notification(
                    db,
                    grievance,
                    recipient_role="Citizen",
                    recipient_name="Citizen (tracking credential)",
                    message=(
                        f"Grievance {grievance_id} completed in a SIMULATED_DEMO. "
                        "No physical repair or real service operation was performed."
                    ),
                    models_module=models_module,
                    payload={
                        "grievance_id": grievance_id,
                        "classification": "SIMULATED_DEMO",
                        "receipt_reference": receipt.receipt_reference,
                        "physical_work_performed": False,
                    },
                    channel="DEV_MOCK_ADAPTER",
                    actor="AI_SYSTEM",
                )
                notification_observation.update(
                    metadata={
                        "notification_status": "DEV_MOCK/SIMULATED_DEMO",
                        "tool_status": notification.delivery_status,
                    }
                )
            if (
                notification.channel != "DEV_MOCK_ADAPTER"
                or notification.delivery_status != "DELIVERED_DEV_MOCK"
            ):
                raise AutoResolutionFailure("SIMULATED_CITIZEN_NOTIFICATION_NOT_RECORDED")
            db.flush()

        return AutoResolutionExecutionResult(
            status="RESOLVED",
            eligibility=eligibility,
            action_execution_id=action_row.id,
            evidence_id=evidence.id,
            receipt_reference=receipt.receipt_reference,
            notification_status=notification.delivery_status,
        )
    except (AutoResolutionFailure, SQLAlchemyError, ValueError, TypeError) as exc:
        error_code = (
            str(exc)
            if isinstance(exc, AutoResolutionFailure)
            else f"AUTO_RESOLUTION_{type(exc).__name__.upper()}"
        )
        failed_action = models_module.ActionExecution(
            idempotency_key=action_idempotency,
            grievance_id=grievance_id,
            action_name=SIMULATED_ROUTINE_ACTION_ID,
            actor="AI_SYSTEM",
            status="FAILED",
            attempt_count=1,
            details="SIMULATED_DEMO action failed; grievance was not resolved.",
            error_message=error_code,
        )
        db.add(failed_action)
        db.add(
            models_module.AuditLog(
                action="AI_AUTO_RESOLUTION_FAILED",
                entity_type="grievance",
                entity_id=grievance_id,
                performed_by="AI_SYSTEM",
                details=f"classification=SIMULATED_DEMO; failure_code={error_code}",
                status="FAILED",
            )
        )
        grievance.requires_human_review = True
        grievance.review_reason = (
            "The simulated auto-resolution failed validation or execution; "
            "manual review is required."
        )
        if grievance.status != "Under Review":
            _advance_status(
                db,
                grievance,
                models_module,
                "Under Review",
                "SIMULATED_DEMO auto-resolution failed; routed to Human Review.",
            )
        db.flush()
        failed_eligibility = eligibility.model_copy(
            update={
                "status": "INELIGIBLE",
                "reason_codes": [error_code],
                "route_to_human_review": True,
            }
        )
        return AutoResolutionExecutionResult(
            status="FAILED",
            eligibility=failed_eligibility,
            action_execution_id=failed_action.id,
        )
