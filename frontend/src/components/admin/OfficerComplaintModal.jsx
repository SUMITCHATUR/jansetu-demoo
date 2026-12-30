import { useCallback, useEffect, useState } from 'react'
import {
  ALLOWED_STATUS_TRANSITIONS,
  adminGetGrievance,
  getGrievanceDuplicateRelationships,
  getGrievanceEvidence,
  getGrievanceEvidenceImage,
  getGrievanceSla,
  getPolicyDecision,
  updateGrievanceStatus,
  uploadOfficerEvidence,
} from '../../api/grievances'
import { EvidenceVerificationPanel } from './EvidenceVerificationPanel'
import {
  formatAdminDate,
  formatPolicyStatus,
  policyStatusSlug,
  resolveAdminError,
  statusSlug,
} from './adminUtils'

function formatRemainingDuration(seconds) {
  if (!Number.isFinite(seconds)) return '—'
  if (seconds <= 0) {
    const overdueHours = Math.round(Math.abs(seconds) / 3600)
    return overdueHours >= 24
      ? `Overdue by ${Math.round(overdueHours / 24)} day(s)`
      : `Overdue by ${overdueHours} hour(s)`
  }
  const totalHours = Math.floor(seconds / 3600)
  const days = Math.floor(totalHours / 24)
  const hours = totalHours % 24
  if (days > 0) return `${days} day(s) ${hours} hr(s) remaining`
  return `${hours} hour(s) remaining`
}

export function OfficerComplaintModal({ grievanceId, onClose, onStatusUpdated }) {
  const [detail, setDetail] = useState(null)
  const [policyDecision, setPolicyDecision] = useState(null)
  const [slaDetail, setSlaDetail] = useState(null)
  const [duplicateInfo, setDuplicateInfo] = useState(null)
  const [photos, setPhotos] = useState([])
  const [loading, setLoading] = useState(true)
  const [evidenceLoading, setEvidenceLoading] = useState(false)
  const [evidenceLoaded, setEvidenceLoaded] = useState(false)
  const [repairPhotos, setRepairPhotos] = useState([])
  const [repairRole, setRepairRole] = useState('after')
  const [repairNote, setRepairNote] = useState('')
  const [evidenceUploading, setEvidenceUploading] = useState(false)
  const [evidenceUploadError, setEvidenceUploadError] = useState('')
  const [evidenceUploadSuccess, setEvidenceUploadSuccess] = useState('')
  const [updating, setUpdating] = useState(false)
  const [error, setError] = useState('')
  const [statusError, setStatusError] = useState('')
  const [statusSuccess, setStatusSuccess] = useState('')
  const [newStatus, setNewStatus] = useState('')
  const [note, setNote] = useState('')

  const loadCaseBundle = useCallback(async (id) => {
    const [grievanceData, policyData, slaData, duplicateData] = await Promise.all([
      adminGetGrievance(id),
      getPolicyDecision(id).catch(() => null),
      getGrievanceSla(id).catch(() => null),
      getGrievanceDuplicateRelationships(id).catch(() => null),
    ])
    return { grievanceData, policyData, slaData, duplicateData }
  }, [])

  useEffect(() => {
    let cancelled = false
    loadCaseBundle(grievanceId)
      .then(({ grievanceData, policyData, slaData, duplicateData }) => {
        if (cancelled) return
        setDetail(grievanceData)
        setPolicyDecision(policyData)
        setSlaDetail(slaData)
        setDuplicateInfo(duplicateData)
        const nextStatuses = ALLOWED_STATUS_TRANSITIONS[grievanceData.status] || []
        setNewStatus(nextStatuses[0] || '')
      })
      .catch((requestError) => {
        if (!cancelled) setError(resolveAdminError(requestError, 'Unable to load complaint.'))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [grievanceId, loadCaseBundle])

  useEffect(
    () => () => photos.forEach((photo) => URL.revokeObjectURL(photo.previewUrl)),
    [photos]
  )

  useEffect(() => {
    function onKeyDown(event) {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  async function loadEvidence() {
    if (!detail) return
    setEvidenceLoading(true)
    setStatusError('')
    const loaded = []
    try {
      const evidence = await getGrievanceEvidence(detail.grievance_id)
      for (const item of evidence) {
        const blob = await getGrievanceEvidenceImage(
          detail.grievance_id,
          item.evidence_id
        )
        loaded.push({ ...item, previewUrl: URL.createObjectURL(blob) })
      }
      setPhotos(loaded)
      setEvidenceLoaded(true)
    } catch (requestError) {
      loaded.forEach((photo) => URL.revokeObjectURL(photo.previewUrl))
      setStatusError(resolveAdminError(requestError, 'Unable to load photo evidence.'))
    } finally {
      setEvidenceLoading(false)
    }
  }

  async function handleUploadEvidence(event) {
    event.preventDefault()
    const form = event.currentTarget
    if (!detail || evidenceUploading) return
    if (repairPhotos.length === 0 && !repairNote.trim()) {
      setEvidenceUploadError('Choose at least one photo or enter an officer note.')
      setEvidenceUploadSuccess('')
      return
    }
    setEvidenceUploading(true)
    setEvidenceUploadError('')
    setEvidenceUploadSuccess('')
    try {
      const result = await uploadOfficerEvidence(detail.grievance_id, {
        photos: repairPhotos,
        evidence_role: repairRole,
        officer_note: repairNote,
      })
      setRepairPhotos([])
      setRepairRole('after')
      setRepairNote('')
      form.reset()
      setEvidenceUploadSuccess(
        `Evidence recorded: ${result.uploaded_count || 0} photo(s), role ${
          result.evidence_role || repairRole
        }.`
      )
      await loadEvidence()
      if (onStatusUpdated) onStatusUpdated()
    } catch (requestError) {
      setEvidenceUploadError(
        resolveAdminError(requestError, 'Unable to upload evidence.')
      )
    } finally {
      setEvidenceUploading(false)
    }
  }

  async function handleVerificationComplete() {
    if (!detail) return
    try {
      const refreshed = await adminGetGrievance(detail.grievance_id)
      setDetail(refreshed)
      if (onStatusUpdated) onStatusUpdated()
    } catch {
      // The verification panel still shows the result; detail refreshes on reopen.
    }
  }

  async function updateStatus(event) {
    event.preventDefault()
    if (!detail || !newStatus) return
    setUpdating(true)
    setStatusError('')
    setStatusSuccess('')
    try {
      const result = await updateGrievanceStatus(
        detail.grievance_id,
        { new_status: newStatus, note: note.trim() || null }
      )
      const { grievanceData, policyData, slaData, duplicateData } = await loadCaseBundle(
        detail.grievance_id
      )
      setDetail(grievanceData)
      setPolicyDecision(policyData)
      setSlaDetail(slaData)
      setDuplicateInfo(duplicateData)
      const nextStatuses = ALLOWED_STATUS_TRANSITIONS[grievanceData.status] || []
      setNewStatus(nextStatuses[0] || '')
      setNote('')
      setStatusSuccess(
        `Status updated from ${result.old_status} to ${result.current_status}.`
      )
      if (onStatusUpdated) await onStatusUpdated()
    } catch (requestError) {
      setStatusError(resolveAdminError(requestError, 'Unable to update complaint status.'))
    } finally {
      setUpdating(false)
    }
  }

  const effectivePolicyStatus = policyDecision?.policy_status || detail?.policy_status
  const effectiveDepartment = policyDecision?.department_assigned || detail?.department || '—'
  const effectiveDepartmentId = policyDecision?.department_id || detail?.department_id
  const effectiveCategory = policyDecision?.validated_category || detail?.category || '—'
  const effectiveCategoryId = policyDecision?.category_id || detail?.category_id
  const effectiveSubcategory = policyDecision?.subcategory || detail?.subcategory || '—'
  const effectiveSlaDays = policyDecision?.sla_days ?? slaDetail?.sla_days ?? detail?.sla_days
  const effectiveDueAt = policyDecision?.due_at || slaDetail?.due_at || detail?.due_at
  const effectiveSlaStatus = slaDetail?.sla_status || detail?.sla_status
  const hasOperationalSla =
    Number(effectiveSlaDays) > 0 &&
    Boolean(effectiveDueAt) &&
    ['ON_TRACK', 'AT_RISK', 'BREACHED', 'RESOLVED'].includes(effectiveSlaStatus)
  const policyEvidence =
    policyDecision?.policy_evidence?.length > 0
      ? policyDecision.policy_evidence
      : detail?.policy_evidence || []
  const statusHistory = detail?.status_history || []
  const duplicateRelationships = duplicateInfo?.relationships || []
  const incidentGroup = duplicateInfo?.incident_group || null
  const duplicateStatus =
    duplicateInfo?.duplicate_detection_status || detail?.duplicate_detection_status || 'NOT_RUN'
  const allowedNext = detail ? ALLOWED_STATUS_TRANSITIONS[detail.status] || [] : []

  return (
    <div
      className="admin-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="officer-complaint-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <section className="admin-modal-sheet">
        <header className="admin-modal-head">
          <div>
            <span className="admin-modal-kicker">AUTHORIZED DEPARTMENT CASE</span>
            <h2 id="officer-complaint-title">{grievanceId}</h2>
          </div>
          <button type="button" className="admin-modal-close" onClick={onClose} aria-label="Close details">
            ×
          </button>
        </header>
        <div className="admin-modal-body">
          {loading && <div className="admin-empty-box" role="status">Loading authorized case…</div>}
          {error && <div className="admin-alert admin-alert-error" role="alert">{error}</div>}
          {detail && (
            <>
              <section className="detail-meta-grid">
                <div>
                  <span>Status</span>
                  <strong>
                    <span className={`admin-badge badge-${statusSlug(detail.status)}`}>
                      {detail.status}
                    </span>
                  </strong>
                </div>
                <div>
                  <span>
                    {detail.routing_classification === 'APPLICATION_CONFIGURED_EVALUATION'
                      ? 'Evaluation Service Desk (Simulated)'
                      : 'Assigned Department'}
                  </span>
                  <strong>
                    {effectiveDepartment}
                    {effectiveDepartmentId ? ` (${effectiveDepartmentId})` : ''}
                  </strong>
                </div>
                <div>
                  <span>Category</span>
                  <strong>
                    {effectiveCategory}
                    {effectiveCategoryId ? ` (${effectiveCategoryId})` : ''}
                  </strong>
                </div>
                <div><span>Subcategory</span><strong>{effectiveSubcategory}</strong></div>
                <div>
                  <span>Assigned Officer / Desk</span>
                  <strong>
                    {detail.assigned_officer ||
                      (detail.officer_assignment_status === 'PENDING_OFFICER_ASSIGNMENT'
                        ? 'Pending Officer Assignment'
                        : '—')}
                  </strong>
                </div>
                <div><span>Location</span><strong>{detail.location || '—'}</strong></div>
                <div><span>Received</span><strong>{formatAdminDate(detail.created_at)}</strong></div>
              </section>

              {detail.ai_intake_assessment && (
                <section className="detail-panel-card">
                  <div className="detail-panel-head">
                    <h3>AI Intake Assessment</h3>
                  </div>
                  {detail.ai_intake_assessment.complaint_summary?.trim() && (
                    <div className="detail-description-box">
                      <span>AI Summary</span>
                      <p>{detail.ai_intake_assessment.complaint_summary}</p>
                    </div>
                  )}
                  {detail.ai_intake_assessment.sentiment && (
                    <p>
                      <strong>Sentiment:</strong> {detail.ai_intake_assessment.sentiment}
                    </p>
                  )}
                  {Number.isFinite(
                    detail.ai_intake_assessment.category_confidence_estimate
                  ) &&
                    detail.ai_intake_assessment.category_confidence_estimate >= 0 &&
                    detail.ai_intake_assessment.category_confidence_estimate <= 1 && (
                      <p>
                        <strong>Category confidence estimate:</strong>{' '}
                        {detail.ai_intake_assessment.category_confidence_estimate}
                        {' '}<span>(Uncalibrated AI estimate; not a probability)</span>
                      </p>
                    )}
                </section>
              )}

              <section className="detail-description-box">
                <span>Complaint description (sensitive information masked)</span>
                <p>{detail.complaint_text}</p>
              </section>

              <section className="detail-panel-card">
                <div className="detail-panel-head policy-card-head">
                  <div>
                    <h3>AI Policy Decision &amp; Department Routing</h3>
                    <p>
                      Deterministic policy routing for{' '}
                      <strong>{effectiveDepartment}</strong>
                    </p>
                  </div>
                  <span
                    className={`admin-badge policy-badge-${policyStatusSlug(effectivePolicyStatus)}`}
                  >
                    {formatPolicyStatus(effectivePolicyStatus)}
                  </span>
                </div>
                <div className="policy-detail-grid">
                  <div>
                    <span>Policy Status</span>
                    <strong>{formatPolicyStatus(effectivePolicyStatus)}</strong>
                  </div>
                  <div>
                    <span>Department Routing</span>
                    <strong>
                      {effectiveDepartment}
                      {effectiveDepartmentId ? ` (${effectiveDepartmentId})` : ''}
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
                      <span>Jurisdiction</span>
                      <strong>{detail.evaluation_jurisdiction.join(', ')}</strong>
                    </div>
                  )}
                  {policyDecision?.decided_at && (
                    <div>
                      <span>Policy Decided At</span>
                      <strong>{formatAdminDate(policyDecision.decided_at)}</strong>
                    </div>
                  )}
                </div>
                {policyEvidence.length > 0 && (
                  <div className="policy-evidence-block">
                    <span>Policy Routing Evidence</span>
                    <ul>
                      {policyEvidence.map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>

              <section className="detail-panel-card">
                <div className="detail-panel-head">
                  <div>
                    <h3>SLA Information</h3>
                    <p>Deadline and operational monitoring status</p>
                  </div>
                </div>
                <div className="policy-detail-grid">
                  <div>
                    <span>SLA Target</span>
                    <strong>
                      {hasOperationalSla
                        ? `${effectiveSlaDays} day(s)`
                        : 'SLA_UNAVAILABLE'}
                    </strong>
                  </div>
                  <div>
                    <span>SLA Deadline</span>
                    <strong>
                      {hasOperationalSla
                        ? formatAdminDate(effectiveDueAt)
                        : '—'}
                    </strong>
                  </div>
                  <div>
                    <span>Current SLA Status</span>
                    <strong>
                      {hasOperationalSla
                        ? (effectiveSlaStatus || 'SLA_UNAVAILABLE')
                        : 'SLA_UNAVAILABLE'}
                    </strong>
                  </div>
                  {slaDetail && (
                    <div>
                      <span>Time Remaining</span>
                      <strong>{formatRemainingDuration(slaDetail.time_remaining_seconds)}</strong>
                    </div>
                  )}
                  {detail.sla_label && (
                    <div>
                      <span>SLA Classification</span>
                      <strong>{detail.sla_label}</strong>
                    </div>
                  )}
                </div>
                {slaDetail?.events?.length > 0 && (
                  <div className="policy-evidence-block">
                    <span>SLA Events ({slaDetail.events.length})</span>
                    <div className="audit-mini-list">
                      {slaDetail.events.map((evt, index) => (
                        <div key={`${evt.evaluation_timestamp}-${index}`} className="audit-mini-item">
                          <div className="audit-mini-top">
                            <strong>
                              {evt.previous_status || 'INITIAL'} → {evt.current_status}
                            </strong>
                            <time>{formatAdminDate(evt.evaluation_timestamp)}</time>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              <section className="detail-panel-card">
                <div className="detail-panel-head policy-card-head">
                  <div>
                    <h3>Duplicate &amp; Incident Group Information</h3>
                    <p>Related grievance detection within authorized access rules</p>
                  </div>
                  <span className="admin-badge badge-standard">{duplicateStatus}</span>
                </div>
                {incidentGroup && (
                  <div className="admin-info-banner">
                    <strong>Incident Group {incidentGroup.group_id}</strong>
                    <p>
                      Linked grievances: {incidentGroup.grievance_ids?.join(', ') || '—'}
                    </p>
                  </div>
                )}
                {duplicateRelationships.length > 0 ? (
                  <div className="audit-mini-list">
                    {duplicateRelationships.map((rel) => (
                      <div key={rel.id} className="audit-mini-item">
                        <div className="audit-mini-top">
                          <strong>Related: {rel.related_grievance_id}</strong>
                          <span className="admin-badge badge-standard">{rel.review_status}</span>
                        </div>
                        <small>
                          Similarity heuristic:{' '}
                          {Number.isFinite(rel.combined_heuristic_score)
                            ? `${(rel.combined_heuristic_score * 100).toFixed(0)}%`
                            : '—'}{' '}
                          · Detected {formatAdminDate(rel.detected_at)}
                        </small>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="admin-muted-empty">
                    No authorized duplicate candidate links recorded for this grievance.
                  </p>
                )}
              </section>

              <section className="detail-panel-card">
                <div className="detail-panel-head">
                  <div>
                    <h3>Grievance History</h3>
                    <p>Status lifecycle transitions and officer notes ({statusHistory.length})</p>
                  </div>
                </div>
                {statusHistory.length === 0 ? (
                  <p className="admin-muted-empty">No status history entries recorded yet.</p>
                ) : (
                  <div className="audit-mini-list">
                    {statusHistory.map((entry, idx) => (
                      <div key={`${entry.changed_at}-${idx}`} className="audit-mini-item">
                        <div className="audit-mini-top">
                          <strong>
                            {entry.old_status ? `${entry.old_status} → ` : ''}
                            {entry.new_status}
                          </strong>
                          <time>{formatAdminDate(entry.changed_at)}</time>
                        </div>
                        {entry.note && <p>{entry.note}</p>}
                        <small>Recorded by: {entry.changed_by}</small>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="detail-panel-card">
                <div className="detail-panel-head">
                  <h3>Permitted evidence</h3>
                  <p>Evidence is available only for authorized department cases.</p>
                </div>
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={loadEvidence}
                  disabled={evidenceLoading}
                >
                  {evidenceLoading ? 'Loading evidence…' : 'Load photo evidence'}
                </button>
                {evidenceLoaded && photos.length === 0 && !evidenceLoading && (
                  <p className="admin-muted-empty">No photo evidence attached to this complaint.</p>
                )}
                {!evidenceLoaded && photos.length === 0 && !evidenceLoading && (
                  <p className="admin-muted-empty">No evidence loaded.</p>
                )}
                <div className="officer-evidence-grid">
                  {photos.map((photo, index) => (
                    <figure className="officer-evidence-photo" key={photo.evidence_id}>
                      <a href={photo.previewUrl} target="_blank" rel="noreferrer">
                        <img src={photo.previewUrl} alt={`Authorized evidence ${index + 1}`} />
                      </a>
                      <figcaption>
                        {photo.evidence_role || 'general'} ·{' '}
                        {(photo.file_size / 1024).toFixed(0)} KB
                      </figcaption>
                    </figure>
                  ))}
                </div>

                <form className="officer-evidence-upload" onSubmit={handleUploadEvidence}>
                  <div>
                    <h4>Attach field evidence</h4>
                    <p>
                      Upload a repair photo (use role &ldquo;after&rdquo;) or a before photo.
                      Original capture timestamp and GPS metadata are extracted privately when
                      present; photos without metadata may need more evidence.
                    </p>
                  </div>
                  <label htmlFor="repair-evidence-role">Evidence role</label>
                  <select
                    id="repair-evidence-role"
                    value={repairRole}
                    onChange={(event) => setRepairRole(event.target.value)}
                    disabled={evidenceUploading}
                  >
                    <option value="after">After repair</option>
                    <option value="before">Before repair</option>
                    <option value="general">General evidence</option>
                  </select>
                  <label htmlFor="repair-evidence-files">Photos (up to 3)</label>
                  <input
                    id="repair-evidence-files"
                    type="file"
                    accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
                    multiple
                    onChange={(event) =>
                      setRepairPhotos(Array.from(event.target.files || []).slice(0, 3))
                    }
                    disabled={evidenceUploading}
                  />
                  <label htmlFor="repair-evidence-note">Officer note (optional)</label>
                  <textarea
                    id="repair-evidence-note"
                    value={repairNote}
                    onChange={(event) => setRepairNote(event.target.value)}
                    maxLength={2000}
                    rows={2}
                    disabled={evidenceUploading}
                  />
                  {evidenceUploadError && (
                    <div className="admin-alert admin-alert-error" role="alert">
                      {evidenceUploadError}
                    </div>
                  )}
                  {evidenceUploadSuccess && (
                    <div className="admin-info-banner" role="status">
                      {evidenceUploadSuccess}
                    </div>
                  )}
                  <button
                    type="submit"
                    className="admin-btn-secondary"
                    disabled={evidenceUploading}
                  >
                    {evidenceUploading ? 'Uploading...' : 'Upload field evidence'}
                  </button>
                </form>

                <EvidenceVerificationPanel
                  grievanceId={detail.grievance_id}
                  onVerificationComplete={handleVerificationComplete}
                />
              </section>

              <form className="detail-panel-card status-update-form" onSubmit={updateStatus}>
                <div className="detail-panel-head">
                  <h3>Update status &amp; notes</h3>
                </div>
                {allowedNext.length === 0 ? (
                  <div className="admin-info-banner">
                    <strong>No officer transitions available from &ldquo;{detail.status}&rdquo;.</strong>
                    <p>
                      Resolved grievances can only be reopened by the citizen through the Citizen Portal.
                    </p>
                  </div>
                ) : (
                  <>
                    <label htmlFor="officer-next-status">New status</label>
                    <select
                      id="officer-next-status"
                      value={newStatus}
                      onChange={(event) => setNewStatus(event.target.value)}
                      disabled={!newStatus || updating}
                    >
                      {allowedNext.map((status) => (
                        <option key={status} value={status}>{status}</option>
                      ))}
                    </select>
                    <label htmlFor="officer-status-note">
                      {newStatus === 'Resolved'
                        ? 'Resolution note (optional)'
                        : 'Action note (optional)'}
                    </label>
                    <textarea
                      id="officer-status-note"
                      rows="3"
                      value={note}
                      onChange={(event) => setNote(event.target.value)}
                      placeholder="Enter field action details or resolution notes..."
                      maxLength={2000}
                      disabled={updating}
                    />
                    {statusError && (
                      <div className="admin-alert admin-alert-error" role="alert">{statusError}</div>
                    )}
                    {statusSuccess && (
                      <div className="admin-alert admin-alert-success" role="status">{statusSuccess}</div>
                    )}
                    <button type="submit" className="admin-btn-primary" disabled={!newStatus || updating}>
                      {updating ? 'Updating…' : 'Save status'}
                    </button>
                  </>
                )}
              </form>
            </>
          )}
        </div>
      </section>
    </div>
  )
}
