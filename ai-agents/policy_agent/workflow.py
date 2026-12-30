import logging
import json
import os
from typing import Any, Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from observability import active_trace_context, observation

from .engine import (
    evaluate_policy,
    is_trusted_policy_decision_output,
    match_category_entries,
)
from .schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
    PolicyEvaluationInput,
)

logger = logging.getLogger("dragon_breath.policy_workflow")


def _is_judging_mode() -> bool:
    return os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"


def _verified_deployment_district_id(decision: PolicyDecisionOutput) -> str | None:
    if not decision._jurisdiction_verified:
        return None

    if _is_judging_mode():
        from execution_modes import JUDGING_DISTRICT_ID

        return JUDGING_DISTRICT_ID

    from environment import is_demo_mode

    if not is_demo_mode():
        return None

    district_id = (os.getenv("JANSETU_DEMO_DISTRICT_ID") or "").strip()
    if (
        not district_id
        or len(district_id) > 50
        or district_id.casefold() in {"all", "*", "unknown", "tbd", "pending"}
    ):
        return None
    return district_id


class PolicyWorkflowState(TypedDict, total=False):
    policy_input: PolicyEvaluationInput
    master_entries: list[CategoryMasterRecordInput]
    department_directory_entries: list[DepartmentDirectoryPolicyEntry] | None
    db: Any
    grievance: Any
    models_module: Any
    decision: PolicyDecisionOutput
    next_stage: Literal["action_agent", "human_review", "clarification_required"]
    assigned_status: str
    assigned_department: str
    assigned_category: str
    action_agent_ready: bool
    action_report: Any
    auto_resolution_status: str
    auto_resolution_report: Any
    case_memory_status: str
    case_memory_report: Any
    organizer_evidence_enabled: bool
    organizer_evidence_opt_in: bool
    organizer_evidence_embedder: Any
    organizer_evidence_status: str
    organizer_evidence_report: Any
    duplicate_detection_status: str
    duplicate_detection_report: Any
    synthetic: bool
    retrieval_provider: Callable[..., Any] | None
    confirmation_consumed: bool
    category_policy_source: str | None
    category_policy_version: str | None


def _persist_decision_to_grievance(
    grievance: Any,
    decision: PolicyDecisionOutput,
) -> None:
    if grievance is None:
        return
    if not is_trusted_policy_decision_output(decision):
        raise ValueError(
            "Grievance persistence requires an unmodified policy-evaluator decision."
        )
    grievance.policy_status = decision.policy_status
    grievance.category_id = decision.category_id
    grievance.department_id = decision.department_id
    grievance.sla_days = decision.sla_days
    grievance.due_at = decision.due_at
    grievance.sensitive = decision.is_sensitive
    grievance.identity_hiding_required = decision.identity_hiding_required
    grievance.requires_human_review = decision.requires_human_review
    grievance.review_reason = decision.review_reason
    grievance.policy_evidence = decision.policy_evidence
    grievance.policy_decided_at = decision.decided_at
    grievance.category = decision.validated_category or "Pending Classification"
    grievance.district_id = _verified_deployment_district_id(decision)
    if (
        decision.policy_status == "APPROVED"
        and not decision.requires_human_review
        and decision.department_assigned
    ):
        grievance.department = decision.department_assigned
    else:
        grievance.department = "Pending Policy Check"


_ORGANIZER_EVIDENCE_AUDIT_ACTION = "ORGANIZER_EVIDENCE_RETRIEVED"
_ORGANIZER_EVIDENCE_AUDIT_SCHEMA = "organizer-evidence-audit-v1"
_ORGANIZER_EVIDENCE_SUCCESS_STATUS = "MATCHES_AVAILABLE"


def _organizer_evidence_audit_payload(result: Any) -> dict[str, Any]:
    """Build an allowlisted, PII-free snapshot of an organizer adapter result."""
    payload: dict[str, Any] = {
        "schema": _ORGANIZER_EVIDENCE_AUDIT_SCHEMA,
        "status": result.status.value,
        "advisory_only": True,
        "government_verification_status": "NOT_PERFORMED",
    }
    workflow_issues = []
    for issue in getattr(result, "issues", ()):
        code = getattr(issue, "code", None)
        code_value = getattr(code, "value", code)
        if isinstance(code_value, str) and code_value:
            workflow_issues.append({"code": code_value})
    if workflow_issues:
        payload["issues"] = workflow_issues
    bundle = getattr(result, "evidence_bundle", None)
    if bundle is None:
        return payload
    try:
        from case_memory_agent.organizer_evidence import (
            is_trusted_organizer_evidence_bundle,
        )
    except ImportError:
        return payload
    if not is_trusted_organizer_evidence_bundle(bundle):
        return payload
    payload.update(
        {
            "dataset_id": bundle.dataset_id,
            "manifest_version": bundle.manifest_version,
            "manifest_sha256": bundle.manifest_sha256,
            "score_semantics": bundle.score_semantics,
            "records": [
                {
                    "record_key": record.record_key,
                    "category_id": record.category_id,
                    "similarity_score": record.semantic_similarity_score,
                    "review_reasons": list(record.review_reasons),
                }
                for record in bundle.records
            ],
            "evidence_issues": [
                {
                    "code": issue.code,
                    "result_index": issue.result_index,
                }
                for issue in bundle.issues
            ],
        }
    )
    return payload


def _organizer_evidence_existing_status(details: object) -> str | None:
    try:
        payload = json.loads(details) if isinstance(details, str) else None
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    status = payload.get("status")
    return status if isinstance(status, str) else None


def _persist_organizer_evidence_audit(
    state: PolicyWorkflowState,
    result: Any,
) -> None:
    """Best-effort idempotent AuditLog snapshot; never alters workflow decisions."""
    db = state.get("db")
    models_module = state.get("models_module")
    grievance = state.get("grievance")
    grievance_id = getattr(grievance, "grievance_id", None)
    audit_model = getattr(models_module, "AuditLog", None)
    if db is None or audit_model is None or not grievance_id:
        return
    status = getattr(result, "status", None)
    status_value = getattr(status, "value", status)
    if status_value in ("DISABLED", "GATE_UNSATISFIED"):
        return
    if not is_trusted_policy_decision_output(state.get("decision")):
        return
    bundle = getattr(result, "evidence_bundle", None)
    if bundle is not None:
        try:
            from case_memory_agent.organizer_evidence import (
                is_trusted_organizer_evidence_bundle,
            )
        except ImportError:
            return
        if not is_trusted_organizer_evidence_bundle(bundle):
            return
    if status_value in (
        _ORGANIZER_EVIDENCE_SUCCESS_STATUS,
        "NO_MATCHES",
    ) and bundle is None:
        return
    try:
        details = json.dumps(
            _organizer_evidence_audit_payload(result),
            ensure_ascii=False,
        )
    except (TypeError, ValueError):
        logger.warning(
            "Organizer evidence audit payload serialization failed for grievance %s.",
            grievance_id,
        )
        return
    try:
        with db.begin_nested():
            existing = (
                db.query(audit_model)
                .filter(
                    audit_model.action == _ORGANIZER_EVIDENCE_AUDIT_ACTION,
                    audit_model.entity_type == "grievance",
                    audit_model.entity_id == grievance_id,
                )
                .first()
            )
            if existing is not None:
                old_status = _organizer_evidence_existing_status(existing.details)
                if (
                    old_status == _ORGANIZER_EVIDENCE_SUCCESS_STATUS
                    and status_value != _ORGANIZER_EVIDENCE_SUCCESS_STATUS
                ):
                    return
                if existing.details == details:
                    return
                existing.details = details
                existing.status = "SUCCESS"
                db.flush()
                return
            db.add(
                audit_model(
                    action=_ORGANIZER_EVIDENCE_AUDIT_ACTION,
                    entity_type="grievance",
                    entity_id=grievance_id,
                    performed_by="AI_SYSTEM",
                    details=details,
                    status="SUCCESS",
                )
            )
            db.flush()
    except Exception:
        logger.warning(
            "Organizer evidence audit persistence failed for grievance %s.",
            grievance_id,
            exc_info=True,
        )


class ConfirmedGrievanceWorkflow:
    """
    LangGraph workflow connecting:
    Citizen Confirmation -> Case Memory Agent -> Policy Agent -> Action Agent (Approved) / Human Review (Officer Queue) / Clarification Required.
    """

    def __init__(self) -> None:
        self._graph = self._build_graph()

    def _confirmation_gate(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        inp = state["policy_input"]
        if not inp.citizen_confirmed:
            return {
                "next_stage": "clarification_required",
                "action_agent_ready": False,
                "action_report": None,
                "case_memory_status": "SKIPPED_UNCONFIRMED",
                "case_memory_report": None,
            }
        if _is_judging_mode():
            return {
                "case_memory_status": "SKIPPED_JUDGING_MODE_ISOLATION",
                "case_memory_report": None,
            }
        return {}

    def _route_after_confirmation(
        self, state: PolicyWorkflowState
    ) -> Literal["case_memory_agent", "policy_agent", "clarification_node"]:
        if state.get("next_stage") == "clarification_required":
            return "clarification_node"
        if _is_judging_mode():
            return "policy_agent"
        return "case_memory_agent"

    def _case_memory_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        """
        Advisory RAG Case Memory retrieval step.
        Retrieves historical grievances/resolutions purely as supporting context.
        Never alters Category Master policy decisions and never breaks grievance submission.
        """
        inp = state["policy_input"]
        db = state.get("db")
        grievance = state.get("grievance")
        models_module = state.get("models_module")
        potential_matches, _ = match_category_entries(
            suggested_category=inp.suggested_category,
            complaint_text=inp.original_complaint,
            problem=inp.problem,
            entries=state.get("master_entries", []),
        )
        sensitive_policy_match = any(
            entry.sensitive or entry.identity_hiding_required
            for entry in potential_matches
        )
        if inp.is_sensitive or sensitive_policy_match:
            if grievance is not None:
                grievance.case_memory_status = (
                    "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED"
                )
            with observation(
                "Case Memory Retrieval",
                metadata={
                    "retrieval_status": "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED",
                    "is_sensitive": True,
                },
            ) as trace:
                trace.update(
                    output={
                        "retrieval_status": "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED",
                        "record_count": 0,
                        "history_status": "SKIPPED",
                    }
                )
            return {
                "case_memory_status": "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED",
                "case_memory_report": None,
            }

        if state.get("synthetic"):
            retrieval_provider = state.get("retrieval_provider")
            with observation(
                "Case Memory Retrieval",
                metadata={
                    "workflow_type": "grievance",
                    "retrieval_status": "STARTED",
                    "provider": "INJECTED_SYNTHETIC",
                },
            ) as trace:
                try:
                    result = (
                        retrieval_provider(
                            db=db,
                            grievance=grievance,
                            policy_input=inp,
                        )
                        if retrieval_provider is not None
                        else None
                    )
                except Exception as exc:
                    trace.update(error_code="SAFE_RETRIEVAL_PROVIDER_FAILED")
                    logger.warning(
                        "Synthetic retrieval unavailable (%s).",
                        type(exc).__name__,
                    )
                    result = None
                if result is None:
                    status = "SKIPPED_SYNTHETIC_RETRIEVAL_UNAVAILABLE"
                    if grievance is not None:
                        grievance.case_memory_status = status
                    trace.update(
                        metadata={
                            "retrieval_status": status,
                            "record_count": 0,
                        },
                        output={
                            "retrieval_status": status,
                            "record_count": 0,
                            "history_status": status,
                        },
                    )
                    return {
                        "case_memory_status": status,
                        "case_memory_report": None,
                    }
                history_status = getattr(
                    result,
                    "history_status",
                    "HISTORY_DATA_UNAVAILABLE",
                )
                matched_count = getattr(result, "matched_count", 0)
                if not isinstance(history_status, str) or history_status not in {
                    "RETRIEVED",
                    "NO_MATCHING_CASES",
                    "HISTORY_DATA_UNAVAILABLE",
                }:
                    history_status = "HISTORY_DATA_UNAVAILABLE"
                if (
                    not isinstance(matched_count, int)
                    or isinstance(matched_count, bool)
                    or matched_count < 0
                ):
                    matched_count = 0
                matched_count = min(matched_count, 10000)
                if grievance is not None:
                    grievance.case_memory_status = history_status
                matches = list(getattr(result, "matches", None) or [])
                synthetic_matches = [
                    match
                    for match in matches
                    if str(getattr(match, "historical_grievance_id", "")).startswith("SYNTH-")
                ]
                embedding_model = getattr(result, "embedding_model", None)
                source_references = [
                    str(match.historical_grievance_id) for match in synthetic_matches
                ]
                similarity_scores = [
                    float(match.similarity_score) for match in synthetic_matches
                ]
                resolution_summaries = [
                    f"{match.historical_grievance_id}: {match.previous_resolution}"
                    for match in synthetic_matches
                    if getattr(match, "previous_resolution", None)
                ]
                trace_metadata: dict[str, Any] = {
                    "retrieval_status": history_status,
                    "record_count": matched_count,
                    "match_count": matched_count,
                    "synthetic": True,
                }
                if embedding_model:
                    trace_metadata["embedding_model"] = embedding_model
                if source_references:
                    trace_metadata["source_references"] = source_references
                if similarity_scores:
                    trace_metadata["similarity_scores"] = similarity_scores
                if resolution_summaries:
                    trace_metadata["resolution_summaries"] = resolution_summaries
                trace.update(
                    metadata=trace_metadata,
                    output={
                        "retrieval_status": history_status,
                        "record_count": matched_count,
                        "match_count": matched_count,
                        "history_status": history_status,
                        "source_references": source_references,
                        "similarity_scores": similarity_scores,
                    },
                )
                return {
                    "case_memory_status": history_status,
                    "case_memory_report": result,
                }

        if db is None or models_module is None:
            return {
                "case_memory_status": "HISTORY_DATA_UNAVAILABLE",
                "case_memory_report": None,
            }

        try:
            from case_memory_agent.rag import (
                persist_case_memory_retrieval,
                retrieve_historical_cases,
            )

            grievance_id = grievance.grievance_id if grievance is not None else inp.grievance_id
            query_text = (grievance.complaint_text if grievance is not None else None) or inp.original_complaint
            with observation(
                "Case Memory Retrieval",
                metadata={
                    "workflow_type": "grievance",
                    "is_sensitive": inp.is_sensitive,
                    "language": inp.detected_language,
                    "retrieval_status": "STARTED",
                },
            ) as trace:
                try:
                    result = retrieve_historical_cases(
                        db=db,
                        models_module=models_module,
                        query_text=query_text,
                        grievance_id=grievance_id,
                        query_language=inp.detected_language,
                        location=inp.location,
                        include_sensitive=False,
                    )
                except Exception:
                    trace.update(error_code="RAG_RETRIEVAL_FAILED")
                    raise
                trace.update(
                    metadata={
                        "retrieval_status": result.history_status,
                        "record_count": result.matched_count,
                        "embedding_model": result.embedding_model,
                        "source_references": (
                            []
                            if inp.is_sensitive
                            else [
                                match.historical_grievance_id
                                for match in result.matches
                            ]
                        ),
                        "similarity_scores": (
                            []
                            if inp.is_sensitive
                            else [match.similarity_score for match in result.matches]
                        ),
                    },
                    output={
                        "retrieval_status": result.history_status,
                        "record_count": result.matched_count,
                        "history_status": result.history_status,
                    },
                )
                if grievance is not None:
                    grievance.case_memory_status = result.history_status
                    persist_case_memory_retrieval(
                        db=db,
                        models_module=models_module,
                        grievance_id=grievance.grievance_id,
                        result=result,
                    )
                    cm_audit = models_module.AuditLog(
                        action="CASE_MEMORY_RETRIEVED",
                        entity_type="Grievance",
                        entity_id=grievance.grievance_id,
                        performed_by="Case Memory Agent",
                        details=(
                            f"status={result.history_status}; matched={result.matched_count}; "
                            f"sensitive_excluded={result.sensitive_excluded_count}; "
                            f"threshold={result.similarity_threshold}"
                        ),
                        status="SUCCESS",
                    )
                    db.add(cm_audit)
                    db.flush()
                    trace.update(
                        metadata={"audit_event_reference": [str(cm_audit.id)]}
                    )
                return {
                    "case_memory_status": result.history_status,
                    "case_memory_report": result,
                }
        except Exception:
            if grievance is not None:
                grievance.case_memory_status = "HISTORY_DATA_UNAVAILABLE"
            return {
                "case_memory_status": "HISTORY_DATA_UNAVAILABLE",
                "case_memory_report": {"error": "RAG_RETRIEVAL_FAILED"},
            }

    def _policy_agent_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        entries = state["master_entries"]
        directory_entries = state.get("department_directory_entries")
        db = state.get("db")
        models_module = state.get("models_module")
        if directory_entries is None and db is not None and models_module is not None:
            directory_rows = (
                db.query(models_module.DepartmentDirectoryEntry)
                .filter(models_module.DepartmentDirectoryEntry.is_active.is_(True))
                .order_by(models_module.DepartmentDirectoryEntry.id.asc())
                .all()
            )
            directory_entries = [
                DepartmentDirectoryPolicyEntry.model_validate(row)
                for row in directory_rows
            ]
        with observation(
            "Policy Evaluation",
            metadata={
                "master_data_available": bool(entries),
                "department_directory_available": bool(directory_entries),
                "is_sensitive": state["policy_input"].is_sensitive,
                "actor": "AI_SYSTEM",
            },
        ) as trace:
            try:
                decision = evaluate_policy(
                    state["policy_input"],
                    entries,
                    directory_entries or [],
                )
            except Exception:
                trace.update(error_code="POLICY_EVALUATION_FAILED")
                raise
            evidence_text = " ".join(decision.policy_evidence).casefold()
            jurisdiction_verified = (
                is_trusted_policy_decision_output(decision)
                and decision._jurisdiction_verified
            )
            directory_verified = (
                "department directory mapping verified" in evidence_text
            )
            with observation(
                "Jurisdiction Verification",
                metadata={
                    "status": "VERIFIED" if jurisdiction_verified else "NOT_VERIFIED",
                    "decision_status": decision.policy_status,
                },
            ):
                pass
            with observation(
                "Department Routing",
                metadata={
                    "actor": "AI_SYSTEM",
                    "status": (
                        "ROUTED"
                        if decision.department_assigned and directory_verified
                        else "HUMAN_REVIEW"
                        if decision.requires_human_review
                        else "UNRESOLVED"
                    ),
                    "department_id": (
                        decision.department_id
                        if decision.policy_status == "APPROVED"
                        and not decision.requires_human_review
                        else None
                    ),
                },
            ):
                pass
            policy_audit_id: str | None = None
            _persist_decision_to_grievance(state.get("grievance"), decision)
            grievance = state.get("grievance")
            if grievance is not None and models_module is not None and db is not None:
                trace_ctx = active_trace_context()
                audit_payload = {
                    "model_identifier": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                    "timestamp": decision.decided_at.isoformat(),
                    "confidence": None,
                    "trace_id": trace_ctx.get("trace_id"),
                    "workflow_execution_id": trace_ctx.get("workflow_execution_id"),
                    "structured_decision": {
                        "policy_status": decision.policy_status,
                        "category_id": decision.category_id,
                        "validated_category": decision.validated_category,
                        "subcategory": decision.subcategory,
                        "department_id": decision.department_id,
                        "sla_days": decision.sla_days,
                        "requires_human_review": decision.requires_human_review,
                    },
                    "policy_evidence": decision.policy_evidence,
                    "actual_action": (
                        "Routed to human review."
                        if decision.requires_human_review
                        else "Routed to backend action execution."
                    ),
                    "human_review_reason": decision.review_reason,
                }
                policy_audit = models_module.AuditLog(
                    action="AI_POLICY_DECISION",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by="AI_SYSTEM",
                    details=json.dumps(audit_payload, ensure_ascii=False),
                    status="SUCCESS",
                )
                db.add(policy_audit)
                db.flush()
                policy_audit_id = str(policy_audit.id)
            policy_meta = {
                "actor": "AI_SYSTEM",
                "policy_decision": decision.policy_status,
                "decision_status": decision.policy_status,
                "master_data_available": bool(entries),
                "department_directory_available": bool(directory_entries),
                "human_review_required": decision.requires_human_review,
                "decision_reason_code": decision.policy_status,
                "category_id": decision.category_id,
                "validated_category": decision.validated_category,
                "subcategory": decision.subcategory,
                "department_id": (
                    decision.department_id
                    if decision.policy_status == "APPROVED" and not decision.requires_human_review
                    else None
                ),
                "department_assigned": (
                    decision.department_assigned
                    if decision.policy_status == "APPROVED" and not decision.requires_human_review
                    else None
                ),
                "sla_days": (
                    decision.sla_days
                    if decision.policy_status == "APPROVED" and not decision.requires_human_review
                    else None
                ),
                "audit_event_reference": [policy_audit_id] if policy_audit_id else [],
            }
            trace.update(
                metadata=policy_meta,
                output={
                    "policy_decision": decision.policy_status,
                    "human_review_required": decision.requires_human_review,
                    "category_id": decision.category_id,
                },
            )
        with observation(
            "Final Decision",
            metadata={
                "actor": "AI_SYSTEM",
                "policy_decision": decision.policy_status,
                "decision_status": decision.policy_status,
                "human_review_required": decision.requires_human_review,
                "model_identifier": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                "category_id": decision.category_id,
                "audit_event_reference": [policy_audit_id] if policy_audit_id else [],
            },
        ):
            pass

        if decision.policy_status == "APPROVED" and not decision.requires_human_review:
            return {
                "decision": decision,
                "next_stage": "action_agent",
            }
        return {
            "decision": decision,
            "next_stage": "human_review",
        }

    def _route_after_policy(
        self, state: PolicyWorkflowState
    ) -> Literal["duplicate_detection_node", "human_review_node"]:
        with observation(
            "Human Review Routing",
            metadata={
                "human_review_required": state.get("next_stage") != "action_agent",
                "review_status": (
                    "POLICY_REVIEW"
                    if state.get("next_stage") != "action_agent"
                    else "NOT_REQUIRED"
                ),
                "policy_decision": state["decision"].policy_status,
            },
        ):
            pass
        if state.get("next_stage") == "action_agent":
            return "duplicate_detection_node"
        return "human_review_node"

    def _route_after_policy_evidence(
        self, state: PolicyWorkflowState
    ) -> Literal[
        "organizer_evidence_node",
        "duplicate_detection_node",
        "human_review_node",
    ]:
        decision = state.get("decision")
        if (
            _is_judging_mode()
            and state.get("organizer_evidence_enabled") is True
            and is_trusted_policy_decision_output(decision)
            and decision.policy_status == "APPROVED"
            and decision.requires_human_review is False
            and decision.is_sensitive is False
            and decision.identity_hiding_required is False
        ):
            return "organizer_evidence_node"
        return self._route_after_policy(state)

    def _organizer_evidence_node(
        self, state: PolicyWorkflowState
    ) -> PolicyWorkflowState:
        try:
            from case_memory_agent.organizer_workflow_adapter import (
                retrieve_organizer_workflow_evidence,
            )
        except ImportError:
            return {
                "organizer_evidence_status": "RETRIEVAL_UNAVAILABLE",
                "organizer_evidence_report": None,
            }

        result = retrieve_organizer_workflow_evidence(
            decision=state["decision"],
            embedder=state.get("organizer_evidence_embedder"),
            enabled=state.get("organizer_evidence_enabled", False),
            opt_in=state.get("organizer_evidence_opt_in", False),
        )
        _persist_organizer_evidence_audit(state, result)
        return {
            "organizer_evidence_status": result.status.value,
            "organizer_evidence_report": result.evidence_bundle,
        }

    def _duplicate_detection_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        db = state.get("db")
        grievance = state.get("grievance")
        models_module = state.get("models_module")
        if db is None or grievance is None or models_module is None:
            return {
                "duplicate_detection_status": "DUPLICATE_CHECK_UNAVAILABLE",
                "duplicate_detection_report": None,
            }

        try:
            from duplicate_detection_agent.detector import check_duplicate_candidates

            with observation(
                "Duplicate Detection",
                metadata={"workflow_type": "grievance"},
            ) as trace:
                try:
                    result = check_duplicate_candidates(db, grievance, models_module)
                except Exception:
                    trace.update(error_code="DUPLICATE_DETECTION_FAILED")
                    raise
                candidates = result.get("candidates", [])
                top_candidate = candidates[0] if candidates else None
                db.flush()
                dup_audit = (
                    db.query(models_module.AuditLog.id)
                    .filter(
                        models_module.AuditLog.entity_id == grievance.grievance_id,
                        models_module.AuditLog.action == "DUPLICATE_DETECTION_COMPLETED",
                    )
                    .order_by(models_module.AuditLog.id.desc())
                    .first()
                )
                trace.update(
                    metadata={
                        "candidate_count": len(candidates),
                        "text_similarity": (
                            top_candidate.semantic_similarity if top_candidate else None
                        ),
                        "location_outcome": (
                            "MATCH"
                            if top_candidate and top_candidate.location_match_score == 1
                            else "UNKNOWN"
                        ),
                        "time_window_result": (
                            "WITHIN_CONFIGURED_WINDOW" if candidates else "NO_MATCH"
                        ),
                        "time_window_days": result.get("time_window_days"),
                        "review_status": (
                            top_candidate.review_status if top_candidate else result["status"]
                        ),
                        "audit_event_reference": [str(dup_audit[0])] if dup_audit else [],
                    },
                    output={
                        "review_status": (
                            top_candidate.review_status if top_candidate else result["status"]
                        ),
                        "candidate_count": len(candidates),
                        "time_window_result": (
                            "WITHIN_CONFIGURED_WINDOW" if candidates else "NO_MATCH"
                        ),
                    },
                )
            return {
                "duplicate_detection_status": result["status"],
                "duplicate_detection_report": result,
            }
        except Exception:
            logger.exception(
                "Duplicate detection unavailable for grievance %s",
                grievance.grievance_id,
            )
            grievance.duplicate_detection_status = "DUPLICATE_CHECK_UNAVAILABLE"
            db.add(
                models_module.AuditLog(
                    action="DUPLICATE_DETECTION_COMPLETED",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by="Duplicate Detection Agent",
                    details="status=DUPLICATE_CHECK_UNAVAILABLE; reason=embedding_or_scoring_error",
                    status="FAILED",
                )
            )
            return {
                "duplicate_detection_status": "DUPLICATE_CHECK_UNAVAILABLE",
                "duplicate_detection_report": None,
            }

    def _route_after_duplicate_detection(
        self, state: PolicyWorkflowState
    ) -> Literal["human_review_node", "auto_resolution_node", "action_agent"]:
        duplicate_status = state.get("duplicate_detection_status")
        requires_review = duplicate_status != "NO_DUPLICATE_FOUND"
        with observation(
            "Human Review Routing",
            metadata={
                "review_status": duplicate_status or "DUPLICATE_CHECK_UNAVAILABLE",
                "human_review_required": requires_review,
            },
        ):
            pass
        if requires_review:
            return "human_review_node"
        if state["decision"].auto_resolution_allowed:
            return "auto_resolution_node"
        return "action_agent"

    def _auto_resolution_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        from action_agent.auto_resolution import execute_simulated_auto_resolution

        decision = state["decision"]
        grievance = state.get("grievance")
        db = state.get("db")
        models_module = state.get("models_module")
        if grievance is None or db is None or models_module is None:
            result_status = "INELIGIBLE"
            reason_codes = ["AUTO_RESOLUTION_CONTEXT_UNAVAILABLE"]
            result = None
        else:
            duplicate_report = state.get("duplicate_detection_report")
            candidates = (
                duplicate_report.get("candidates")
                if isinstance(duplicate_report, dict)
                else None
            )
            candidate_count = len(candidates) if isinstance(candidates, list) else None
            with observation(
                "Controlled Simulated Auto Resolution",
                as_type="tool",
                controlled_auto_resolution=True,
                metadata={
                    "actor": "AI_SYSTEM",
                    "classification": "SIMULATED_DEMO",
                    "category_id": decision.category_id,
                },
            ) as trace:
                result = execute_simulated_auto_resolution(
                    db,
                    grievance,
                    models_module,
                    policy_input=state["policy_input"],
                    decision=decision,
                    confirmation_consumed=state.get("confirmation_consumed", False),
                    duplicate_status=state.get("duplicate_detection_status"),
                    duplicate_candidate_count=candidate_count,
                    synthetic=state.get("synthetic", False),
                    category_policy_source=state.get("category_policy_source"),
                    category_policy_version=state.get("category_policy_version"),
                )
                result_status = result.status
                reason_codes = result.eligibility.reason_codes
                trace.update(
                    metadata={
                        "eligibility": result.eligibility.status,
                        "reason_codes": reason_codes,
                        "tool_status": result.status,
                        "classification": "SIMULATED_DEMO",
                        "evidence_id": result.evidence_id,
                        "receipt_reference": result.receipt_reference,
                        "action_result": (
                            {
                                "action_id": "demo.routine-resolution.v1",
                                "result": "SIMULATED_COMPLETION",
                                "physical_work_performed": False,
                            }
                            if result.status == "RESOLVED"
                            else None
                        ),
                        "actor": "AI_SYSTEM",
                        "category_policy_version": (
                            result.eligibility.category_policy_version
                        ),
                        "idempotency_outcome": (
                            "REUSED"
                            if result.idempotent_reuse
                            else (
                                "CREATED"
                                if result.status == "RESOLVED"
                                else (
                                    "FAILED"
                                    if result.status == "FAILED"
                                    else "NOT_ATTEMPTED"
                                )
                            )
                        ),
                        "notification_status": (
                            "DEV_MOCK/SIMULATED_DEMO"
                            if result.notification_status
                            else None
                        ),
                    },
                    error_code=(
                        "AUTO_RESOLUTION_NOT_COMPLETED"
                        if result.status != "RESOLVED"
                        else None
                    ),
                )

        if result_status == "RESOLVED" and result is not None:
            return {
                "auto_resolution_status": "RESOLVED",
                "auto_resolution_report": result.model_dump(),
                "assigned_status": "Resolved",
                "assigned_department": decision.department_assigned or "Pending Policy Check",
                "assigned_category": decision.validated_category or "Pending Classification",
                "action_agent_ready": False,
            }

        safe_action_fallback = (
            is_trusted_policy_decision_output(decision)
            and decision.policy_status == "APPROVED"
            and decision.requires_human_review is False
            and decision.is_sensitive is False
            and decision.identity_hiding_required is False
            and bool(decision.department_id)
            and bool(decision.department_assigned)
            and getattr(decision, "_jurisdiction_verified", False) is True
            and grievance is not None
            and getattr(grievance, "sensitive", None) is False
            and getattr(grievance, "identity_hiding_required", None) is False
            and state.get("confirmation_consumed") is True
            and state.get("duplicate_detection_status") == "NO_DUPLICATE_FOUND"
        )

        report = result.model_dump() if result is not None else None

        if safe_action_fallback:
            return {
                "decision": decision,
                "auto_resolution_status": result_status,
                "auto_resolution_report": report,
                "next_stage": "action_agent",
                "action_agent_ready": True,
            }

        reason = "Controlled simulated auto-resolution was not completed."
        review_reason = f"{reason} Reasons: {', '.join(reason_codes)}."
        review_decision = decision.model_copy(
            update={
                "requires_human_review": True,
                "review_reason": review_reason,
                "policy_evidence": [
                    *decision.policy_evidence,
                    f"AUTO_RESOLUTION_INELIGIBLE: {','.join(reason_codes)}",
                ],
            }
        )
        if grievance is not None:
            grievance.policy_status = review_decision.policy_status
            grievance.requires_human_review = review_decision.requires_human_review
            grievance.review_reason = review_decision.review_reason
            grievance.policy_evidence = review_decision.policy_evidence
        return {
            "decision": review_decision,
            "auto_resolution_status": result_status,
            "auto_resolution_report": report,
            "next_stage": "human_review",
        }

    @staticmethod
    def _route_after_auto_resolution(
        state: PolicyWorkflowState,
    ) -> Literal["human_review_node", "action_agent", "done"]:
        if state.get("auto_resolution_status") == "RESOLVED":
            return "done"
        if state.get("next_stage") == "action_agent":
            return "action_agent"
        return "human_review_node"

    def _action_agent_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        decision = state["decision"]
        db = state.get("db")
        grievance = state.get("grievance")
        models_module = state.get("models_module")

        if db is not None and grievance is not None and models_module is not None:
            from action_agent.executor import get_action_executor
            from action_agent.tools import extract_webhook_trace_metadata

            with observation(
                "Action Agent Execution",
                as_type="tool",
                metadata={"tool_name": "execute_for_decision", "actor": "AI_SYSTEM"},
            ) as trace:
                latest_audit = (
                    db.query(models_module.AuditLog.id)
                    .order_by(models_module.AuditLog.id.desc())
                    .first()
                )
                previous_audit_id = latest_audit[0] if latest_audit else 0
                try:
                    report = get_action_executor().execute_for_decision(
                        db=db,
                        grievance=grievance,
                        decision=decision,
                        models_module=models_module,
                        actor="AI_SYSTEM",
                        synthetic=bool(state.get("synthetic")),
                    )
                except Exception:
                    trace.update(error_code="HUMAN_REVIEW_QUEUE_FAILED")
                    raise
                webhook_action = next(
                    (
                        action
                        for action in report.executed_actions
                        if action.action_name == "trigger_webhook"
                    ),
                    None,
                )
                webhook_meta = (
                    extract_webhook_trace_metadata(webhook_action)
                    if webhook_action is not None
                    else {}
                )
                trace.update(
                    metadata={
                        "tool_status": "FAILED" if report.failed_actions else "SUCCESS",
                        "retry_count": sum(
                            max(0, action.attempt_count - 1)
                            for action in report.executed_actions
                        ),
                        "audit_event_reference": [
                            str(row[0])
                            for row in (
                                db.query(models_module.AuditLog.id)
                                .filter(
                                    models_module.AuditLog.entity_id
                                    == grievance.grievance_id,
                                    models_module.AuditLog.id > previous_audit_id,
                                )
                                .order_by(models_module.AuditLog.id.asc())
                                .limit(50)
                                .all()
                            )
                        ],
                        "notification_status": [
                            notification.delivery_status
                            for notification in report.notifications[:20]
                        ],
                        "final_status": report.final_status,
                        **webhook_meta,
                    },
                    output={
                        "action_status": (
                            "FAILED" if report.failed_actions else "SUCCESS"
                        ),
                        "tool_count": len(report.executed_actions),
                    },
                )
            return {
                "assigned_status": report.final_status,
                "assigned_department": report.assigned_department,
                "assigned_category": decision.validated_category or "Pending Classification",
                "action_agent_ready": True,
                "action_report": report,
            }

        return {
            "assigned_status": "Assigned",
            "assigned_department": decision.department_assigned or "Pending Policy Check",
            "assigned_category": decision.validated_category or "Pending Classification",
            "action_agent_ready": True,
            "action_report": None,
        }

    def _human_review_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        decision = state["decision"]
        db = state.get("db")
        grievance = state.get("grievance")
        models_module = state.get("models_module")

        duplicate_status = state.get("duplicate_detection_status")
        if duplicate_status is not None and duplicate_status != "NO_DUPLICATE_FOUND":
            report = state.get("duplicate_detection_report") or {}
            candidate_ids = [
                candidate.matched_grievance_id
                for candidate in report.get("candidates", [])
            ]
            if duplicate_status == "POSSIBLE_DUPLICATE":
                duplicate_reason = (
                    "Possible related grievance(s) require officer review: "
                    + ", ".join(candidate_ids)
                )
                audit_action = "DUPLICATE_REVIEW_REQUIRED"
                audit_status = "SUCCESS"
            else:
                duplicate_reason = (
                    "Duplicate detection was unavailable or inconclusive; "
                    "manual review is required."
                )
                audit_action = "DUPLICATE_CHECK_UNAVAILABLE"
                audit_status = "FAILED"
            reason = "; ".join(
                item
                for item in (decision.review_reason, duplicate_reason)
                if item
            )
            if grievance is not None and db is not None and models_module is not None:
                old_status = grievance.status
                grievance.status = "Under Review"
                grievance.requires_human_review = True
                grievance.review_reason = reason
                db.add(
                    models_module.StatusHistory(
                        grievance_pk=grievance.id,
                        old_status=old_status,
                        new_status="Under Review",
                        changed_by="Duplicate Detection Agent",
                        note=reason,
                    )
                )
                dup_review_audit = models_module.AuditLog(
                    action=audit_action,
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by="Duplicate Detection Agent",
                    details=reason,
                    status=audit_status,
                )
                db.add(dup_review_audit)
                db.flush()
                dup_review_audit_id = str(dup_review_audit.id)
            else:
                dup_review_audit_id = None
            with observation(
                "Human Review Routing",
                metadata={
                    "review_status": duplicate_status,
                    "human_review_required": True,
                    "audit_event_reference": (
                        [dup_review_audit_id] if dup_review_audit_id else []
                    ),
                },
            ):
                pass
            with observation(
                "Human Review Decision",
                metadata={
                    "actor": "AI_SYSTEM",
                    "review_status": "UNDER_REVIEW",
                    "decision_reason_code": (
                        "POSSIBLE_DUPLICATE"
                        if duplicate_status == "POSSIBLE_DUPLICATE"
                        else "DUPLICATE_CHECK_UNAVAILABLE"
                    ),
                    "human_review_required": True,
                },
            ):
                pass
            return {
                "next_stage": "human_review",
                "assigned_status": "Under Review",
                "assigned_department": (
                    grievance.department if grievance is not None
                    else decision.department_assigned or "Pending Policy Check"
                ),
                "assigned_category": decision.validated_category or "Pending Classification",
                "action_agent_ready": False,
                "action_report": None,
            }

        with observation(
            "Human Review Decision",
            metadata={
                "actor": "AI_SYSTEM",
                "review_status": "QUEUED_FOR_HUMAN_REVIEW",
                "decision_reason_code": decision.policy_status,
                "human_review_required": True,
            },
        ):
            pass

        if db is not None and grievance is not None and models_module is not None:
            from action_agent.executor import get_action_executor
            from action_agent.tools import extract_webhook_trace_metadata

            with observation(
                "Human Review Routing",
                metadata={
                    "actor": "AI_SYSTEM",
                    "review_status": "POLICY_REVIEW",
                    "human_review_required": True,
                    "policy_decision": decision.policy_status,
                },
            ) as trace:
                latest_audit = (
                    db.query(models_module.AuditLog.id)
                    .order_by(models_module.AuditLog.id.desc())
                    .first()
                )
                previous_audit_id = latest_audit[0] if latest_audit else 0
                report = get_action_executor().execute_for_decision(
                    db=db,
                    grievance=grievance,
                    decision=decision,
                    models_module=models_module,
                    actor="AI_SYSTEM",
                    synthetic=bool(state.get("synthetic")),
                )
                trace.update(
                    metadata={
                        "actor": "AI_SYSTEM",
                        "tool_status": "FAILED" if report.failed_actions else "SUCCESS",
                        "audit_event_reference": [
                            str(row[0])
                            for row in (
                                db.query(models_module.AuditLog.id)
                                .filter(
                                    models_module.AuditLog.entity_id
                                    == grievance.grievance_id,
                                    models_module.AuditLog.id > previous_audit_id,
                                )
                                .order_by(models_module.AuditLog.id.asc())
                                .limit(50)
                                .all()
                            )
                        ],
                        "notification_status": [
                            notification.delivery_status
                            for notification in report.notifications[:20]
                        ],
                        "final_status": report.final_status,
                    }
                )
            return {
                "assigned_status": report.final_status,
                "assigned_department": report.assigned_department,
                "assigned_category": decision.validated_category or "Pending Classification",
                "action_agent_ready": False,
                "action_report": report,
            }

        return {
            "assigned_status": "Under Review",
            "assigned_department": (
                decision.department_assigned
                if decision.policy_status == "HUMAN_REVIEW_REQUIRED" and decision.department_assigned
                else "Pending Policy Check"
            ),
            "assigned_category": decision.validated_category or "Pending Classification",
            "action_agent_ready": False,
            "action_report": None,
        }

    def _clarification_node(self, state: PolicyWorkflowState) -> PolicyWorkflowState:
        return {
            "assigned_status": "Clarification Required",
            "assigned_department": "Pending Policy Check",
            "assigned_category": "Pending Classification",
            "action_agent_ready": False,
            "action_report": None,
        }

    def _build_graph(self):
        graph = StateGraph(PolicyWorkflowState)
        graph.add_node("confirmation_gate", self._confirmation_gate)
        graph.add_node("case_memory_agent", self._case_memory_node)
        graph.add_node("policy_agent", self._policy_agent_node)
        graph.add_node("organizer_evidence_node", self._organizer_evidence_node)
        graph.add_node("duplicate_detection_node", self._duplicate_detection_node)
        graph.add_node("auto_resolution_node", self._auto_resolution_node)
        graph.add_node("action_agent", self._action_agent_node)
        graph.add_node("human_review_node", self._human_review_node)
        graph.add_node("clarification_node", self._clarification_node)

        graph.add_edge(START, "confirmation_gate")
        graph.add_conditional_edges(
            "confirmation_gate",
            self._route_after_confirmation,
            {
                "case_memory_agent": "case_memory_agent",
                "policy_agent": "policy_agent",
                "clarification_node": "clarification_node",
            },
        )
        graph.add_edge("case_memory_agent", "policy_agent")
        graph.add_conditional_edges(
            "policy_agent",
            self._route_after_policy_evidence,
            {
                "organizer_evidence_node": "organizer_evidence_node",
                "duplicate_detection_node": "duplicate_detection_node",
                "human_review_node": "human_review_node",
            },
        )
        graph.add_conditional_edges(
            "organizer_evidence_node",
            self._route_after_policy,
            {
                "duplicate_detection_node": "duplicate_detection_node",
                "human_review_node": "human_review_node",
            },
        )
        graph.add_conditional_edges(
            "duplicate_detection_node",
            self._route_after_duplicate_detection,
            {
                "action_agent": "action_agent",
                "auto_resolution_node": "auto_resolution_node",
                "human_review_node": "human_review_node",
            },
        )
        graph.add_conditional_edges(
            "auto_resolution_node",
            self._route_after_auto_resolution,
            {
                "done": END,
                "action_agent": "action_agent",
                "human_review_node": "human_review_node",
            },
        )
        graph.add_edge("action_agent", END)
        graph.add_edge("human_review_node", END)
        graph.add_edge("clarification_node", END)
        return graph.compile()

    def run(
        self,
        policy_input: PolicyEvaluationInput,
        master_entries: list[CategoryMasterRecordInput],
        *,
        department_directory_entries: list[DepartmentDirectoryPolicyEntry] | None = None,
        db: Any = None,
        grievance: Any = None,
        models_module: Any = None,
        synthetic: bool = False,
        retrieval_provider: Callable[..., Any] | None = None,
        organizer_evidence_enabled: bool = False,
        organizer_evidence_opt_in: bool = False,
        organizer_evidence_embedder: Any = None,
        confirmation_consumed: bool = False,
        category_policy_source: str | None = None,
        category_policy_version: str | None = None,
    ) -> PolicyWorkflowState:
        workflow_state: PolicyWorkflowState = {
            "policy_input": policy_input,
            "master_entries": master_entries,
            "department_directory_entries": department_directory_entries,
            "db": db,
            "grievance": grievance,
            "models_module": models_module,
            "synthetic": synthetic,
            "retrieval_provider": retrieval_provider,
            "confirmation_consumed": confirmation_consumed,
            "category_policy_source": category_policy_source,
            "category_policy_version": category_policy_version,
        }
        if _is_judging_mode() and organizer_evidence_enabled is True:
            workflow_state.update(
                {
                    "organizer_evidence_enabled": True,
                    "organizer_evidence_opt_in": organizer_evidence_opt_in,
                    "organizer_evidence_embedder": organizer_evidence_embedder,
                }
            )
        return self._graph.invoke(workflow_state)


_default_workflow: ConfirmedGrievanceWorkflow | None = None


def get_policy_workflow() -> ConfirmedGrievanceWorkflow:
    global _default_workflow
    if _default_workflow is None:
        _default_workflow = ConfirmedGrievanceWorkflow()
    return _default_workflow
