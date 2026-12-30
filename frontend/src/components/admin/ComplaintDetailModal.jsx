import { useEffect, useState } from 'react'
import {
  ALLOWED_STATUS_TRANSITIONS,
  adminGetGrievance,
  completeHumanReview,
  getAuditLogs,
  getGrievanceActions,
  getGrievanceCaseMemory,
  getGrievanceEvidence,
  getGrievanceEvidenceImage,
  getPolicyDecision,
  updateGrievanceStatus,
} from '../../api/grievances'
import { EvidenceVerificationPanel } from './EvidenceVerificationPanel'
import {
  formatAdminDate,
  formatPolicyStatus,
  formatSensitiveFlag,
  isHumanReviewCase,
  policyStatusSlug,
  resolveAdminError,
  statusSlug,
} from './adminUtils'

export function ComplaintDetailModal({
  grievanceId,
  userRole = '',
  onClose,
  onStatusUpdated,
}) {
  const [detail, setDetail] = useState(null)
  const [policyDecision, setPolicyDecision] = useState(null)
  const [actionData, setActionData] = useState(null)
  const [caseMemory, setCaseMemory] = useState(null)
  const [auditLogs, setAuditLogs] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const [newStatus, setNewStatus] = useState('')
  const [note, setNote] = useState('')
  const [confirmPending, setConfirmPending] = useState(false)
  const [updating, setUpdating] = useState(false)
  const [updateError, setUpdateError] = useState('')
  const [updateSuccess, setUpdateSuccess] = useState('')
  const [reviewNote, setReviewNote] = useState('')
  const [reviewUpdating, setReviewUpdating] = useState(false)
  const [reviewError, setReviewError] = useState('')
  const [reviewSuccess, setReviewSuccess] = useState('')
  const [evidencePhotos, setEvidencePhotos] = useState([])
  const [evidenceLoading, setEvidenceLoading] = useState(false)
  const [evidenceLoaded, setEvidenceLoaded] = useState(false)
  const [evidenceError, setEvidenceError] = useState('')

  useEffect(
    () => () => evidencePhotos.forEach((photo) => URL.revokeObjectURL(photo.previewUrl)),
    [evidencePhotos]
  )

  async function handleVerificationComplete(result) {
    if (!result?.human_review_required || !grievanceId) return
    try {
      const [grievanceData, logsData] = await Promise.all([
        adminGetGrievance(grievanceId),
        getAuditLogs(grievanceId),
      ])
      setDetail(grievanceData)
      setAuditLogs(Array.isArray(logsData) ? logsData : [])
      if (onStatusUpdated) onStatusUpdated()
    } catch {
      // The verification panel still shows the result; detail refreshes on reopen.
    }
  }

  async function handleLoadEvidence(event) {
    if (event) event.preventDefault()
    if (!detail) return

    setEvidenceLoading(true)
    setEvidenceError('')
    setEvidenceLoaded(false)
    setEvidencePhotos([])
    const loadedPhotos = []
    try {
      const evidence = await getGrievanceEvidence(detail.grievance_id)
      for (const item of evidence) {
        const blob = await getGrievanceEvidenceImage(
          detail.grievance_id,
          item.evidence_id
        )
        loadedPhotos.push({ ...item, previewUrl: URL.createObjectURL(blob) })
      }
      setEvidencePhotos(loadedPhotos)
      setEvidenceLoaded(true)
    } catch (err) {
      loadedPhotos.forEach((photo) => URL.revokeObjectURL(photo.previewUrl))
      setEvidenceError(resolveAdminError(err, 'Unable to load private photo evidence.'))
    } finally {
      setEvidenceLoading(false)
    }
  }

  async function loadComplaintBundle(id) {
    setLoading(true)
    setError('')
    try {
      const [grievanceData, policyData, actionsRes, memoryRes, logsData] = await Promise.all([
        adminGetGrievance(id),
        getPolicyDecision(id).catch(() => null),
        getGrievanceActions(id).catch(() => null),
        getGrievanceCaseMemory(id).catch(() => null),
        getAuditLogs(id),
      ])
      setDetail(grievanceData)
      setPolicyDecision(policyData)
      setActionData(actionsRes)
      setCaseMemory(memoryRes)
      setAuditLogs(Array.isArray(logsData) ? logsData : [])

      const allowed = ALLOWED_STATUS_TRANSITIONS[grievanceData.status] || []
      setNewStatus(allowed[0] || '')
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to load complaint details.'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!grievanceId) return
    let cancelled = false

    Promise.all([
      adminGetGrievance(grievanceId),
      getPolicyDecision(grievanceId).catch(() => null),
      getGrievanceActions(grievanceId).catch(() => null),
      getGrievanceCaseMemory(grievanceId).catch(() => null),
      getAuditLogs(grievanceId),
    ])
      .then(([grievanceData, policyData, actionsRes, memoryRes, logsData]) => {
        if (cancelled) return
        setDetail(grievanceData)
        setPolicyDecision(policyData)
        setActionData(actionsRes)
        setCaseMemory(memoryRes)
        setAuditLogs(Array.isArray(logsData) ? logsData : [])
        const allowed = ALLOWED_STATUS_TRANSITIONS[grievanceData.status] || []
        setNewStatus(allowed[0] || '')
        setError('')
      })
      .catch((err) => {
        if (!cancelled) {
          setError(resolveAdminError(err, 'Unable to load complaint details.'))
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [grievanceId])

  useEffect(() => {
    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        onClose()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [onClose])

  if (!grievanceId) return null

  const allowedNext = detail ? ALLOWED_STATUS_TRANSITIONS[detail.status] || [] : []
  const sensitiveInfo = formatSensitiveFlag(detail?.sensitive)
  const effectivePolicyStatus = policyDecision?.policy_status || detail?.policy_status
  const effectiveCategory = policyDecision?.validated_category || detail?.category || '—'
  const effectiveCategoryId = policyDecision?.category_id || detail?.category_id
  const effectiveSubcategory =
    effectiveCategory !== 'Pending Classification'
      ? policyDecision?.subcategory || detail?.subcategory || null
      : null
  const effectiveIdentityHiding =
    policyDecision?.identity_hiding_required ?? detail?.identity_hiding_required
  const effectiveHumanReview =
    policyDecision?.requires_human_review ?? detail?.requires_human_review
  const humanReviewCompletionRecorded = auditLogs.some(
    (log) => log.action === 'HUMAN_REVIEW_COMPLETED'
  )
  const humanReviewStateLabel =
    detail?.requires_human_review === true
      ? 'Review pending'
      : humanReviewCompletionRecorded
        ? 'Review completed'
        : 'No review pending'
  const recommendedDepartment =
    effectiveHumanReview && policyDecision?.department_recommended
      ? policyDecision.department_recommended
      : null
  const persistedDepartment =
    effectivePolicyStatus === 'APPROVED' &&
    !effectiveHumanReview &&
    detail?.department &&
    detail.department !== 'Pending Policy Check'
      ? detail.department
      : null
  const effectiveDepartment = persistedDepartment || recommendedDepartment || '—'
  const effectiveDepartmentId = persistedDepartment || recommendedDepartment
    ? detail?.department_id || policyDecision?.department_id
    : null
  const effectiveSlaDays = policyDecision?.sla_days ?? detail?.sla_days
  const effectiveDueAt = policyDecision?.due_at || detail?.due_at
  const effectiveSlaStatus = detail?.sla_status
  const hasOperationalSla =
    Number(effectiveSlaDays) > 0 &&
    Boolean(effectiveDueAt) &&
    ['ON_TRACK', 'AT_RISK', 'BREACHED', 'RESOLVED'].includes(effectiveSlaStatus)
  const routingStatus = isHumanReviewCase(detail)
    ? 'Human Review'
    : persistedDepartment
      ? 'Assigned'
      : 'Unassigned'
  const effectiveReason = policyDecision?.review_reason || detail?.review_reason
  const effectiveEvidence = policyDecision?.policy_evidence || detail?.policy_evidence || []
  const aiAssessment = detail?.ai_intake_assessment
  const hasCategoryConfidence =
    Number.isFinite(aiAssessment?.category_confidence_estimate) &&
    aiAssessment.category_confidence_estimate >= 0 &&
    aiAssessment.category_confidence_estimate <= 1

  function handleRequestConfirm(event) {
    event.preventDefault()
    setUpdateError('')
    setUpdateSuccess('')

    if (!newStatus || !allowedNext.includes(newStatus)) {
      setUpdateError('Please select a valid target status.')
      return
    }
    setConfirmPending(true)
  }

  async function handleConfirmUpdate() {
    if (!detail) return
    setUpdating(true)
    setUpdateError('')
    setUpdateSuccess('')
    try {
      const result = await updateGrievanceStatus(detail.grievance_id, {
        new_status: newStatus,
        note: note.trim() || null,
      })
      setConfirmPending(false)
      setNote('')
      setUpdateSuccess(
        `Status updated from ${result.old_status} to ${result.current_status}.`
      )
      await loadComplaintBundle(detail.grievance_id)
      if (onStatusUpdated) {
        await onStatusUpdated()
      }
    } catch (err) {
      setConfirmPending(false)
      setUpdateError(resolveAdminError(err, 'Failed to update complaint status.'))
    } finally {
      setUpdating(false)
    }
  }

  async function handleCompleteHumanReview(event) {
    event.preventDefault()
    if (!detail || detail.requires_human_review !== true) return

    setReviewUpdating(true)
    setReviewError('')
    setReviewSuccess('')
    try {
      await completeHumanReview(detail.grievance_id, reviewNote.trim())
      setReviewNote('')
      setReviewSuccess(
        'Human review completed. The grievance status and safety restrictions are unchanged.'
      )
      await loadComplaintBundle(detail.grievance_id)
      if (onStatusUpdated) await onStatusUpdated()
    } catch (err) {
      setReviewError(resolveAdminError(err, 'Failed to complete human review.'))
    } finally {
      setReviewUpdating(false)
    }
  }

  return (
    <div
      className="admin-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="complaint-detail-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="admin-modal-sheet">
        <div className="admin-modal-head">
          <div>
            <span className="admin-modal-kicker">GRIEVANCE RECORD &amp; POLICY CASE WORKSPACE</span>
            <h2 id="complaint-detail-title">{grievanceId}</h2>
          </div>
          <div className="admin-modal-head-actions">
            <button
              type="button"
              className="admin-btn-secondary"
              onClick={() => loadComplaintBundle(grievanceId)}
              disabled={loading || updating}
            >
              {loading ? 'Refreshing…' : 'Refresh'}
            </button>
            <button
              type="button"
              className="admin-modal-close"
              onClick={onClose}
              aria-label="Close details"
            >
              ✕
            </button>
          </div>
        </div>

        <div className="admin-modal-body">
          {loading && !detail ? (
            <div className="admin-empty-box">
              Loading complaint details, policy decision, and audit logs…
            </div>
          ) : error ? (
            <div className="admin-alert admin-alert-error" role="alert">
              {error}
            </div>
          ) : detail ? (
            <>
              {/* Metadata Grid */}
              <section className="detail-meta-grid">
                <div>
                  <span>Grievance ID</span>
                  <strong className="mono">{detail.grievance_id}</strong>
                </div>
                <div>
                  <span>Current Status</span>
                  <strong>
                    <span className={`admin-badge badge-${statusSlug(detail.status)}`}>
                      {detail.status}
                    </span>
                  </strong>
                </div>
                <div>
                  <span>Validated Category</span>
                  <strong>
                    {effectiveCategory}
                    {effectiveCategoryId ? ` (${effectiveCategoryId})` : ''}
                  </strong>
                </div>
                <div>
                  <span>Validated Subcategory</span>
                  <strong>
                    {effectiveSubcategory ||
                      (effectiveCategory === 'Pending Classification'
                        ? 'Pending Classification'
                        : '—')}
                  </strong>
                </div>
                <div>
                  <span>Citizen Category Suggestion</span>
                  <strong>{detail.citizen_category || '—'}</strong>
                </div>
                <div>
                  <span>
                    {recommendedDepartment
                      ? 'Policy-matched Department (not assigned)'
                      : detail.routing_classification === 'APPLICATION_CONFIGURED_EVALUATION'
                      ? 'Evaluation Service Desk (Simulated)'
                      : 'Assigned Department'}
                  </span>
                  <strong>
                    {effectiveDepartment}
                    {effectiveDepartmentId ? ` (${effectiveDepartmentId})` : ''}
                  </strong>
                </div>
                <div>
                  <span>Department Routing</span>
                  <strong>
                    <span
                      className={`admin-badge ${
                        routingStatus === 'Human Review'
                          ? 'badge-under-review'
                          : routingStatus === 'Assigned'
                            ? 'badge-assigned'
                            : 'badge-pending'
                      }`}
                    >
                      {routingStatus}
                    </span>
                  </strong>
                </div>
                {detail.routing_classification && (
                  <div>
                    <span>Routing Policy Label</span>
                    <strong>{detail.routing_classification} (Not Official Government Policy)</strong>
                  </div>
                )}
                {detail.evaluation_jurisdiction?.length > 0 && (
                  <div>
                    <span>Evaluation Jurisdiction</span>
                    <strong>{detail.evaluation_jurisdiction.join(', ')}</strong>
                  </div>
                )}
                <div>
                  <span>Assigned Officer / Desk</span>
                  <strong>
                    {detail.assigned_officer ||
                      (detail.officer_assignment_status === 'PENDING_OFFICER_ASSIGNMENT'
                        ? 'Pending Assignment'
                        : detail.officer_assignment_status === 'HUMAN_REVIEW_PENDING'
                          ? 'Human Review Pending'
                          : '—')}
                  </strong>
                </div>
                <div>
                  <span>Location</span>
                  <strong>{detail.location || '—'}</strong>
                </div>
                <div>
                  <span>Landmark</span>
                  <strong>{detail.landmark || '—'}</strong>
                </div>
                <div>
                  <span>Submission Date</span>
                  <strong>{formatAdminDate(detail.created_at)}</strong>
                </div>
                <div>
                  <span>Sensitive Flag</span>
                  <strong>
                    <span className={`admin-badge badge-${sensitiveInfo.tone}`}>
                      {sensitiveInfo.label}
                    </span>
                  </strong>
                </div>
                <div>
                  <span>Identity Hiding</span>
                  <strong>{effectiveIdentityHiding ? 'Required' : 'Not Required'}</strong>
                </div>
              </section>

              {aiAssessment && (
                <section className="detail-panel-card">
                  <div className="detail-panel-head">
                    <h3>AI Intake Assessment</h3>
                  </div>
                  {aiAssessment.complaint_summary?.trim() && (
                    <div className="detail-description-box">
                      <span>AI Summary</span>
                      <p>{aiAssessment.complaint_summary}</p>
                    </div>
                  )}
                  {aiAssessment.sentiment && (
                    <p><strong>Sentiment:</strong> {aiAssessment.sentiment}</p>
                  )}
                  {hasCategoryConfidence && (
                    <p>
                      <strong>Category confidence estimate:</strong>{' '}
                      {aiAssessment.category_confidence_estimate}
                      {aiAssessment.ai_suggested_category
                        ? ` for ${aiAssessment.ai_suggested_category}`
                        : ''}
                      {' '}<span>(Uncalibrated AI estimate; not a probability)</span>
                    </p>
                  )}
                </section>
              )}

              <section className="detail-description-box">
                <span>Complaint Description</span>
                <p>{detail.complaint_text}</p>
              </section>

              <section className="detail-panel-card priority-assessment-card">
                <div className="detail-panel-head">
                  <h3>Priority Assessment · Proposed Demo Rubric</h3>
                  <p>{detail.priority_assessment?.notice}</p>
                </div>
                {detail.priority_assessment && (
                  <>
                    <div className="priority-assessment-summary">
                      <div>
                        <span>Assessment status</span>
                        <strong>{detail.priority_assessment.assessment_status}</strong>
                      </div>
                      <div>
                        <span>Priority band</span>
                        <strong>
                          {detail.priority_assessment.priority_band || 'Not scored — factors unknown'}
                        </strong>
                      </div>
                      <div>
                        <span>Factor total</span>
                        <strong>
                          {detail.priority_assessment.total_score ?? 'Incomplete'} / 12
                        </strong>
                      </div>
                      <div>
                        <span>Rubric version</span>
                        <strong>{detail.priority_assessment.rubric_version}</strong>
                      </div>
                    </div>
                    <p className="priority-calculation-method">
                      {detail.priority_assessment.calculation_method}
                    </p>
                    <div className="priority-factor-grid">
                      {[
                        ['Severity', detail.priority_assessment.severity],
                        ['Urgency', detail.priority_assessment.urgency],
                        ['Affected population', detail.priority_assessment.affected_population],
                      ].map(([label, factor]) => (
                        <article className="priority-factor-card" key={label}>
                          <span>{label}</span>
                          <strong>
                            {factor.value === null || factor.value === undefined
                              ? 'UNKNOWN'
                              : `${factor.value} · ${factor.label}`}
                          </strong>
                          <p>{factor.reason}</p>
                        </article>
                      ))}
                    </div>
                    <p className="priority-assessment-caveat">
                      Advisory only. This proposed rubric does not change grievance status,
                      department routing, SLA, or duplicate review.
                    </p>
                  </>
                )}
              </section>

              <section className="detail-panel-card officer-evidence-card">
                <div className="detail-panel-head">
                  <h3>Private Photo Evidence</h3>
                  <p>
                    Evidence is served only after authorization and is not included in public
                    grievance responses.
                  </p>
                </div>
                <div className="officer-evidence-access">
                  <button
                    type="button"
                    className="admin-btn-secondary"
                    onClick={() => handleLoadEvidence()}
                    disabled={evidenceLoading}
                  >
                    {evidenceLoading ? 'Loading photos…' : 'View photo evidence'}
                  </button>
                </div>
                {evidenceError && (
                  <div className="admin-alert admin-alert-error" role="alert">
                    {evidenceError}
                  </div>
                )}
                {evidenceLoaded && evidencePhotos.length === 0 && (
                  <p className="admin-muted-empty">No photos are attached to this grievance.</p>
                )}
                {evidencePhotos.length > 0 && (
                  <div className="officer-evidence-grid">
                    {evidencePhotos.map((photo, index) => (
                      <figure className="officer-evidence-photo" key={photo.evidence_id}>
                        <a
                          href={photo.previewUrl}
                          target="_blank"
                          rel="noreferrer"
                          aria-label={`Open evidence photo ${index + 1}`}
                        >
                          <img
                            src={photo.previewUrl}
                            alt={`Grievance ${detail.grievance_id} evidence ${index + 1}`}
                          />
                        </a>
                        <figcaption>
                          Photo {index + 1} · {photo.evidence_role || 'general'} ·{' '}
                          {(photo.file_size / 1024).toFixed(0)} KB
                        </figcaption>
                      </figure>
                    ))}
                  </div>
                )}
                <EvidenceVerificationPanel
                  grievanceId={detail.grievance_id}
                  onVerificationComplete={handleVerificationComplete}
                />
              </section>

              {/* Policy Decision Card */}
              <section className="detail-panel-card">
                <div className="detail-panel-head policy-card-head">
                  <div>
                    <h3>Policy Agent Decision</h3>
                    <p>
                      Authoritative Category Master verification via{' '}
                      <code>GET /policy/decisions/{detail.grievance_id}</code>
                    </p>
                  </div>
                  <span
                    className={`admin-badge policy-badge-${policyStatusSlug(
                      effectivePolicyStatus
                    )}`}
                  >
                    {formatPolicyStatus(effectivePolicyStatus)}
                  </span>
                </div>

                {userRole === 'ADMIN' && (
                  <section className="detail-panel-card">
                    <div className="detail-panel-head">
                      <div>
                        <h3>Human Review Completion</h3>
                        <p>
                          Completing review does not change the grievance status or remove
                          sensitive and identity-protection restrictions.
                        </p>
                      </div>
                      <span
                        className={`admin-badge ${
                          detail.requires_human_review
                            ? 'badge-under-review'
                            : 'badge-standard'
                        }`}
                      >
                        {humanReviewStateLabel}
                      </span>
                    </div>
                    {humanReviewCompletionRecorded && (
                      <p className="admin-muted-empty">
                        Completion details and the Admin reviewer are recorded in the audit history.
                      </p>
                    )}
                    {detail.requires_human_review === true && (
                      <form className="status-update-form" onSubmit={handleCompleteHumanReview}>
                        <div className="admin-filter-group">
                          <label htmlFor="human-review-completion-note">
                            Review outcome / completion note
                          </label>
                          <textarea
                            id="human-review-completion-note"
                            rows="3"
                            maxLength={1000}
                            value={reviewNote}
                            onChange={(event) => setReviewNote(event.target.value)}
                            required
                            disabled={reviewUpdating}
                          />
                        </div>
                        {reviewError && (
                          <div className="admin-alert admin-alert-error" role="alert">
                            {reviewError}
                          </div>
                        )}
                        {reviewSuccess && (
                          <div className="admin-alert admin-alert-success" role="status">
                            {reviewSuccess}
                          </div>
                        )}
                        <button
                          type="submit"
                          className="admin-btn-primary"
                          disabled={reviewUpdating || !reviewNote.trim()}
                        >
                          {reviewUpdating ? 'Completing Review…' : 'Complete Human Review'}
                        </button>
                      </form>
                    )}
                  </section>
                )}

                <div className="policy-detail-grid">
                  <div>
                    <span>Policy Decision</span>
                    <strong>{formatPolicyStatus(effectivePolicyStatus)}</strong>
                  </div>
                  <div>
                    <span>SLA Target</span>
                    <strong>{hasOperationalSla ? `${effectiveSlaDays} day(s)` : 'SLA_UNAVAILABLE'}</strong>
                  </div>
                  <div>
                    <span>SLA Deadline</span>
                    <strong>{hasOperationalSla ? formatAdminDate(effectiveDueAt) : '—'}</strong>
                  </div>
                  <div>
                    <span>Current SLA Status</span>
                    <strong>
                      {hasOperationalSla ? (detail.sla_status || 'SLA_UNAVAILABLE') : 'SLA_UNAVAILABLE'}
                    </strong>
                  </div>
                  <div>
                    <span>Human Review Required</span>
                    <strong>{effectiveHumanReview ? 'Yes (Review Queue)' : 'No'}</strong>
                  </div>
                  {detail.sla_label && (
                    <div>
                      <span>SLA Classification</span>
                      <strong>{detail.sla_label}</strong>
                    </div>
                  )}
                </div>

                {effectiveReason && (
                  <div className="policy-reason-box">
                    <span>Human-Review Fallback / Policy Decision Reason</span>
                    <p>{effectiveReason}</p>
                  </div>
                )}

                {effectiveEvidence.length > 0 && (
                  <div className="policy-evidence-block">
                    <span>Policy Evidence</span>
                    <ul>
                      {effectiveEvidence.map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>

              {/* Action Agent Executions & Notifications */}
              <section className="detail-panel-card">
                <div className="detail-panel-head policy-card-head">
                  <div>
                    <h3>Action Agent &amp; Notification Execution</h3>
                    <p>
                      Controlled backend tool executions via{' '}
                      <code>GET /admin/grievances/{detail.grievance_id}/actions</code>
                    </p>
                  </div>
                  {actionData?.failed_count > 0 && (
                    <span className="admin-badge badge-reopened">
                      {actionData.failed_count} Failed Action(s)
                    </span>
                  )}
                </div>

                {!actionData ? (
                  <p className="admin-muted-empty">No Action Agent records loaded.</p>
                ) : (
                  <div className="action-detail-stack">
                    {actionData.actions?.length > 0 ? (
                      <div className="audit-mini-list">
                        {actionData.actions.map((act) => (
                          <div key={act.id} className="audit-mini-item">
                            <div className="audit-mini-top">
                              <div>
                                <code className="audit-action-tag">{act.action_name}</code>{' '}
                                <span
                                  className={`admin-badge action-status-${String(
                                    act.status
                                  ).toLowerCase()}`}
                                >
                                  {act.status}
                                </span>
                              </div>
                              <time>{formatAdminDate(act.updated_at)}</time>
                            </div>
                            {act.details && <p>{act.details}</p>}
                            {act.error_message && (
                              <p className="action-error-msg">Error: {act.error_message}</p>
                            )}
                            <small>
                              Actor: {act.actor} · Attempts: {act.attempt_count}
                            </small>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="admin-muted-empty">No automated actions recorded for this case.</p>
                    )}

                    {actionData.notifications?.length > 0 && (
                      <div className="policy-evidence-block">
                        <span>Notifications ({actionData.notifications.length})</span>
                        <div className="audit-mini-list">
                          {actionData.notifications.map((notif) => (
                            <div key={notif.id} className="audit-mini-item">
                              <div className="audit-mini-top">
                                <strong>
                                  {notif.recipient_name} ({notif.recipient_role})
                                </strong>
                                <span className="admin-badge badge-standard">
                                  {notif.channel} · {notif.delivery_status}
                                </span>
                              </div>
                              <p>{notif.message}</p>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </section>

              {/* Case Memory (Historical RAG Context — Advisory Only) */}
              <section className="detail-panel-card">
                <div className="detail-panel-head policy-card-head">
                  <div>
                    <h3>Case Memory (Historical Precedents · Advisory Only)</h3>
                    <p>
                      Retrieved via <code>GET /admin/case-memory/{detail.grievance_id}</code> · Does not
                      override Category Master policy decisions
                    </p>
                  </div>
                  <span
                    className={`admin-badge ${
                      caseMemory?.history_status === 'RETRIEVED'
                        ? 'badge-resolved'
                        : caseMemory?.history_status === 'NO_MATCHING_CASES'
                          ? 'badge-under-review'
                          : 'badge-reopened'
                    }`}
                  >
                    {caseMemory?.history_status || detail.case_memory_status || 'HISTORY_DATA_UNAVAILABLE'}
                  </span>
                </div>

                {!caseMemory || caseMemory.history_status === 'HISTORY_DATA_UNAVAILABLE' ? (
                  <div className="admin-info-banner">
                    <strong>HISTORY_DATA_UNAVAILABLE:</strong> No historical grievance archive is loaded
                    yet, so no prior precedents were retrieved.
                  </div>
                ) : caseMemory.matches?.length === 0 ? (
                  <div className="admin-info-banner">
                    <strong>No Matching Historical Cases:</strong> {caseMemory.message}
                  </div>
                ) : (
                  <div>
                    {caseMemory.contextual_summary && (
                      <div className="policy-reason-box">
                        <span>RAG Summary ({caseMemory.summary_model || 'Advisory'})</span>
                        <p>{caseMemory.contextual_summary}</p>
                      </div>
                    )}
                    <div className="audit-mini-list" style={{ marginTop: '10px' }}>
                      {caseMemory.matches.map((match) => (
                        <div key={match.historical_grievance_id} className="audit-mini-item">
                          <div className="audit-mini-top">
                            <strong>
                              {match.historical_grievance_id} · Similarity{' '}
                              {(Number(match.similarity_score) * 100).toFixed(1)}%
                            </strong>
                            <span className="admin-badge badge-standard">
                              {match.dataset_reference || match.status || 'Historical Archive'}
                            </span>
                          </div>
                          <p style={{ marginTop: '4px' }}>
                            <strong>Prior Complaint:</strong> {match.complaint_details}
                          </p>
                          <p style={{ marginTop: '4px' }}>
                            <strong>Previous Resolution:</strong>{' '}
                            {match.previous_resolution || 'Not recorded in dataset'}
                          </p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              {/* Status Management */}
              <section className="detail-panel-card">
                <div className="detail-panel-head">
                  <div>
                    <h3>Status Management</h3>
                    <p>
                      Transition via <code>PATCH /officer/grievances/{detail.grievance_id}/status</code>
                    </p>
                  </div>
                </div>

                {allowedNext.length === 0 ? (
                  <div className="admin-info-banner">
                    <strong>No officer transitions available from &ldquo;{detail.status}&rdquo;.</strong>
                    <p>
                      Per backend workflow rules, Resolved grievances can only be reopened by the
                      citizen through the Citizen Portal.
                    </p>
                  </div>
                ) : (
                  <form className="status-update-form" onSubmit={handleRequestConfirm}>
                    <div className="status-form-row">
                      <div className="admin-filter-group">
                        <label htmlFor="detail-new-status">Target Status</label>
                        <select
                          id="detail-new-status"
                          value={newStatus}
                          onChange={(event) => {
                            setNewStatus(event.target.value)
                            setConfirmPending(false)
                          }}
                          disabled={updating}
                        >
                          {allowedNext.map((status) => (
                            <option key={status} value={status}>
                              {status}
                            </option>
                          ))}
                        </select>
                      </div>

                    </div>

                    <div className="admin-filter-group">
                      <label htmlFor="detail-note">Action Note (Optional)</label>
                      <textarea
                        id="detail-note"
                        rows="2"
                        value={note}
                        onChange={(event) => setNote(event.target.value)}
                        placeholder="Add remarks regarding assignment, review, or field action..."
                        disabled={updating}
                      />
                    </div>

                    {updateError && (
                      <div className="admin-alert admin-alert-error" role="alert">
                        {updateError}
                      </div>
                    )}
                    {updateSuccess && (
                      <div className="admin-alert admin-alert-success" role="status">
                        {updateSuccess}
                      </div>
                    )}

                    {confirmPending ? (
                      <div className="confirm-update-box" role="region" aria-label="Confirm status update">
                        <p>
                          Confirm status transition for <strong>{detail.grievance_id}</strong>:{' '}
                          <span className={`admin-badge badge-${statusSlug(detail.status)}`}>
                            {detail.status}
                          </span>{' '}
                          →{' '}
                          <span className={`admin-badge badge-${statusSlug(newStatus)}`}>
                            {newStatus}
                          </span>
                        </p>
                        <div className="confirm-actions">
                          <button
                            type="button"
                            className="admin-btn-primary"
                            onClick={handleConfirmUpdate}
                            disabled={updating}
                          >
                            {updating ? 'Updating Status…' : 'Confirm Status Update'}
                          </button>
                          <button
                            type="button"
                            className="admin-btn-secondary"
                            onClick={() => setConfirmPending(false)}
                            disabled={updating}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="status-form-actions">
                        <button type="submit" className="admin-btn-primary" disabled={updating}>
                          Update Status
                        </button>
                      </div>
                    )}
                  </form>
                )}
              </section>

              {/* Tracking Timeline & Audit Logs */}
              <div className="detail-two-col">
                <section className="detail-panel-card">
                  <div className="detail-panel-head">
                    <div>
                      <h3>Current Grievance Status</h3>
                      <p>Current status from the authorized staff record.</p>
                    </div>
                  </div>
                  <strong>
                    <span className={`admin-badge badge-${statusSlug(detail.status)}`}>
                      {detail.status}
                    </span>
                  </strong>
                </section>

                <section className="detail-panel-card">
                  <div className="detail-panel-head">
                    <div>
                      <h3>Audit Logs</h3>
                      <p>
                        Fetched from <code>GET /admin/audit-logs/{detail.grievance_id}</code> (
                        {auditLogs.length} entries)
                      </p>
                    </div>
                  </div>
                  {auditLogs.length === 0 ? (
                    <p className="admin-muted-empty">No audit logs found for this grievance.</p>
                  ) : (
                    <div className="audit-mini-list">
                      {auditLogs.map((log) => (
                        <div key={log.id} className="audit-mini-item">
                          <div className="audit-mini-top">
                            <code className="audit-action-tag">{log.action}</code>
                            <time>{formatAdminDate(log.created_at)}</time>
                          </div>
                          {log.details && <p>{log.details}</p>}
                          <small>Performed by: {log.performed_by || '—'}</small>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>
            </>
          ) : null}
        </div>
      </div>
    </div>
  )
}
