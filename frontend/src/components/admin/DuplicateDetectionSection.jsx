import { useCallback, useEffect, useState } from 'react'
import {
  checkDuplicateCandidates,
  confirmRelatedIncident,
  dismissDuplicateCandidate,
  getDuplicateDetectionOverview,
  selectIncidentPrimary,
  assignIncidentPrimary,
} from '../../api/grievances'
import {
  formatAdminDate,
  resolveAdminError,
  resolveIncidentPrimaryId,
  validatePrimaryAssignment,
} from './adminUtils'

export function DuplicateErrorAlert({ message }) {
  if (!message) return null
  return (
    <div className="admin-alert admin-alert-error" role="alert">
      {message}
    </div>
  )
}

function percentage(value) {
  return value == null ? '—' : `${(Number(value) * 100).toFixed(1)}%`
}

function statusClass(status) {
  if (status === 'CONFIRMED_RELATED_INCIDENT') return 'badge-resolved'
  if (status === 'POSSIBLE_DUPLICATE') return 'badge-under-review'
  if (status === 'DISMISSED_DUPLICATE_CANDIDATE') return 'badge-reopened'
  return ''
}

export function DuplicateDetectionSection({
  onSelectComplaint,
  initialOverview = { candidates: [], incident_groups: [] },
  initialError = '',
}) {
  const [overview, setOverview] = useState(initialOverview)
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState(initialError)
  const [reason, setReason] = useState('')
  const [grievanceId, setGrievanceId] = useState('')
  const [checkResult, setCheckResult] = useState(null)
  const [primarySelections, setPrimarySelections] = useState({})
  const [assignmentResults, setAssignmentResults] = useState({})

  const loadOverview = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setOverview(await getDuplicateDetectionOverview())
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to load duplicate detection records.'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    getDuplicateDetectionOverview()
      .then((data) => {
        if (!cancelled) {
          setOverview(data)
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(resolveAdminError(err, 'Unable to load duplicate detection records.'))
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
  }, [])

  async function checkGrievance(event) {
    event.preventDefault()
    setBusyId('check')
    setError('')
    try {
      setCheckResult(await checkDuplicateCandidates(grievanceId))
      await loadOverview()
    } catch (err) {
      setError(resolveAdminError(err, 'Duplicate check failed.'))
    } finally {
      setBusyId(null)
    }
  }

  async function decide(candidate, decision) {
    if (reason.trim().length < 5) {
      setError('Enter a decision reason of at least five characters.')
      return
    }
    setBusyId(candidate.id)
    setError('')
    try {
      const payload = { reason: reason.trim() }
      if (decision === 'confirm') {
        await confirmRelatedIncident(candidate.id, payload)
      } else {
        await dismissDuplicateCandidate(candidate.id, payload)
      }
      await loadOverview()
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to save officer decision.'))
    } finally {
      setBusyId(null)
    }
  }

  async function selectPrimary(group) {
    const primaryGrievanceId = primarySelections[group.group_id]
    if (!primaryGrievanceId) {
      setError('Select a primary complaint for this incident group.')
      return
    }
    if (reason.trim().length < 5) {
      setError('Enter a primary-selection reason of at least five characters.')
      return
    }
    setBusyId(`select:${group.group_id}`)
    setError('')
    try {
      await selectIncidentPrimary(group.group_id, {
        primary_grievance_id: primaryGrievanceId,
        reason: reason.trim(),
      })
      await loadOverview()
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to select the primary complaint.'))
    } finally {
      setBusyId(null)
    }
  }

  async function executePrimaryAssignment(group) {
    const persistedPrimaryId = group?.primary?.primary_grievance_id || null
    const blocker = validatePrimaryAssignment({
      persistedPrimaryId,
      reason,
    })
    if (blocker) {
      setError(blocker)
      return
    }
    // Send the persisted primary — never an unsaved dropdown selection.
    const primaryGrievanceId = resolveIncidentPrimaryId(
      group,
      primarySelections[group.group_id]
    )
    setBusyId(`assign:${group.group_id}`)
    setError('')
    try {
      const result = await assignIncidentPrimary(group.group_id, {
        primary_grievance_id: primaryGrievanceId,
        reason: reason.trim(),
      })
      setAssignmentResults((current) => ({
        ...current,
        [group.group_id]: result,
      }))
      await loadOverview()
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to execute the primary assignment.'))
    } finally {
      setBusyId(null)
    }
  }

  const candidates = Array.isArray(overview?.candidates) ? overview.candidates : []
  const groups = Array.isArray(overview?.incident_groups) ? overview.incident_groups : []

  return (
    <div className="admin-section">
      <div className="admin-notice-banner">
        <strong>Human-reviewed incident suggestions:</strong> Scores are transparent heuristics, not
        calibrated probabilities. Similar text alone is never sufficient when known locations differ.
        No complaint is merged, rejected, deleted, or closed by this feature.
      </div>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Duplicate Detection Controls</h3>
            <p>
              Compare live grievances using the existing multilingual embedding model and a{' '}
              {overview?.time_window_days || 14}-day configurable window.
            </p>
          </div>
          <button type="button" className="admin-btn-secondary" onClick={loadOverview} disabled={loading}>
            {loading ? 'Loading…' : 'Refresh'}
          </button>
        </div>
        <div className="status-update-form">
          <div className="status-form-row">
            <div className="admin-filter-group">
              <label htmlFor="duplicate-reason">Decision reason</label>
              <input
                id="duplicate-reason"
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                maxLength={1000}
                placeholder="Required for officer decisions"
              />
            </div>
          </div>
          <form className="status-form-row" onSubmit={checkGrievance}>
            <div className="admin-filter-group" style={{ flex: 1 }}>
              <label htmlFor="duplicate-grievance-id">Check live grievance ID</label>
              <input
                id="duplicate-grievance-id"
                value={grievanceId}
                onChange={(event) => setGrievanceId(event.target.value)}
                required
                placeholder="GRV-..."
              />
            </div>
            <button type="submit" className="admin-btn-primary" disabled={busyId === 'check'}>
              {busyId === 'check' ? 'Checking…' : 'Check Candidates'}
            </button>
          </form>
        </div>
        <DuplicateErrorAlert message={error} />
        {checkResult && (
          <div className="admin-info-banner" role="status">
            {checkResult.grievance_id}: <strong>{checkResult.status}</strong> —{' '}
            {checkResult.candidates?.length || 0} possible candidate(s); window{' '}
            {checkResult.time_window_days} days.
          </div>
        )}
      </section>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Suggested Relationships</h3>
            <p>Original grievance records and citizen tracking IDs remain separate.</p>
          </div>
        </div>
        <DuplicateErrorAlert message={error} />
        {candidates.length === 0 ? (
          <div className="admin-info-banner">
            {loading ? 'Loading persisted duplicate candidates…' : 'No duplicate suggestions are stored. No synthetic or placeholder groups are shown.'}
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Incident Group ID</th>
                  <th>Original Complaint ID</th>
                  <th>Possible Related Complaint ID</th>
                  <th>Text Similarity</th>
                  <th>Location Match</th>
                  <th>Time Proximity</th>
                  <th>Combined Score</th>
                  <th>Review Status</th>
                  <th>Officer Actions</th>
                </tr>
              </thead>
              <tbody>
                {candidates.map((candidate) => {
                  const group = groups.find((item) =>
                    item.grievance_ids?.includes(candidate.original_grievance_id)
                  )
                  return (
                    <tr key={candidate.id}>
                      <td className="mono-cell">{group?.group_id || 'Pending review'}</td>
                      <td>
                        <button type="button" className="admin-btn-link" onClick={() => onSelectComplaint(candidate.original_grievance_id)}>
                          {candidate.original_grievance_id}
                        </button>
                      </td>
                      <td>
                        <button type="button" className="admin-btn-link" onClick={() => onSelectComplaint(candidate.matched_grievance_id)}>
                          {candidate.matched_grievance_id}
                        </button>
                      </td>
                      <td>{percentage(candidate.semantic_similarity)}</td>
                      <td>{percentage(candidate.location_match_score)}</td>
                      <td>{percentage(candidate.time_proximity_score)}</td>
                      <td>
                        <strong>{percentage(candidate.combined_heuristic_score)}</strong>
                        <div style={{ fontSize: '11px', color: '#64748b' }}>heuristic</div>
                      </td>
                      <td>
                        <span className={`admin-badge ${statusClass(candidate.review_status)}`}>
                          {candidate.review_status}
                        </span>
                      </td>
                      <td>
                        <div className="duplicate-actions">
                          <button
                            type="button"
                            className="admin-btn-secondary"
                            onClick={() => onSelectComplaint(candidate.original_grievance_id)}
                          >
                            View Details
                          </button>
                          {candidate.review_status === 'POSSIBLE_DUPLICATE' && (
                            <>
                              <button
                                type="button"
                                className="admin-btn-primary"
                                disabled={busyId === candidate.id}
                                onClick={() => decide(candidate, 'confirm')}
                              >
                                Confirm Related Incident
                              </button>
                              <button
                                type="button"
                                className="admin-btn-secondary"
                                disabled={busyId === candidate.id}
                                onClick={() => decide(candidate, 'dismiss')}
                              >
                                Dismiss Suggestion
                              </button>
                            </>
                          )}
                          {candidate.decided_at && (
                            <small>{candidate.reviewer_id} · {formatAdminDate(candidate.decided_at)}</small>
                          )}
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Confirmed Incident Groups</h3>
            <p>Only officer-confirmed groups appear here; each grievance keeps its own lifecycle.</p>
          </div>
        </div>
        <DuplicateErrorAlert message={error} />
        {groups.length === 0 ? (
          <div className="admin-info-banner">No confirmed incident groups yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr><th>Incident Group ID</th><th>Complaint Members</th><th>Primary Selection</th><th>Review Assignment</th><th>Created By</th><th>Created At</th></tr>
              </thead>
              <tbody>
                {groups.map((group) => (
                  <tr key={group.group_id}>
                    <td className="mono-cell">{group.group_id}</td>
                    <td>{group.grievance_ids?.map((id) => (
                      <button key={id} type="button" className="admin-btn-link" onClick={() => onSelectComplaint(id)}>
                        {id}
                      </button>
                    ))}</td>
                    <td>
                      {group.confirmed ? (
                        <div>
                          <select
                            aria-label={`Primary complaint for ${group.group_id}`}
                            value={
                              primarySelections[group.group_id]
                              || group.primary?.primary_grievance_id
                              || ''
                            }
                            onChange={(event) =>
                              setPrimarySelections((current) => ({
                                ...current,
                                [group.group_id]: event.target.value,
                              }))
                            }
                          >
                            <option value="">Select primary</option>
                            {group.grievance_ids?.map((id) => (
                              <option key={id} value={id}>{id}</option>
                            ))}
                          </select>
                          {group.primary?.primary_grievance_id && (
                            <small>
                              Saved: {group.primary.primary_grievance_id}
                              {group.primary.selected_by ? ` · ${group.primary.selected_by}` : ''}
                            </small>
                          )}
                          <button
                            type="button"
                            className="admin-btn-secondary"
                            disabled={busyId === `select:${group.group_id}`}
                            onClick={() => selectPrimary(group)}
                          >
                            {busyId === `select:${group.group_id}` ? 'Saving…' : 'Save Primary'}
                          </button>
                        </div>
                      ) : (
                        <small>Duplicate confirmation required</small>
                      )}
                    </td>
                    <td>
                      {group.confirmed ? (
                        <div>
                          <button
                            type="button"
                            className="admin-btn-primary"
                            disabled={busyId === `assign:${group.group_id}`}
                            onClick={() => executePrimaryAssignment(group)}
                          >
                            {busyId === `assign:${group.group_id}` ? 'Executing…' : 'Review & Assign Primary'}
                          </button>
                          {assignmentResults[group.group_id]?.primary_grievance && (
                            <small>
                              Assigned: {assignmentResults[group.group_id].primary_grievance.status}
                              {' · '}
                              {assignmentResults[group.group_id].primary_grievance.department || 'Department pending'}
                            </small>
                          )}
                        </div>
                      ) : (
                        <small>Assignment unavailable</small>
                      )}
                    </td>
                    <td>{group.created_by}</td>
                    <td>{formatAdminDate(group.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
