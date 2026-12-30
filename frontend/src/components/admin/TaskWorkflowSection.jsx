/**
 * Extension 03: Task Workflow Section
 *
 * Provides the Task Workflow panel in the Admin/Officer Command Center:
 * - Grievance task list with dependency indicators and status badges
 * - Task status updates (admin)
 * - Hand-off with loop/escalation indicators
 * - Full hand-off history per task
 * - Officer's authorized task queue (officer role)
 */
import { useCallback, useEffect, useState } from 'react'
import {
  decomposeGrievanceIntoTasks,
  getOfficerTaskQueue,
  getTaskDetails,
  handoffOfficerTask,
  handoffTask,
  listGrievanceTasks,
  updateOfficerTaskStatus,
  updateTaskStatus,
} from '../../api/grievances'

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function formatDate(value) {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return '—'
  return new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(d)
}

function statusBadgeClass(status) {
  const s = (status || '').toUpperCase()
  if (s === 'COMPLETED') return 'task-badge task-badge--completed'
  if (s === 'BLOCKED') return 'task-badge task-badge--blocked'
  if (s === 'ESCALATED') return 'task-badge task-badge--escalated'
  if (s === 'HANDED_OFF') return 'task-badge task-badge--handed-off'
  if (s === 'IN_PROGRESS') return 'task-badge task-badge--in-progress'
  if (s === 'ASSIGNED') return 'task-badge task-badge--assigned'
  return 'task-badge task-badge--pending'
}

const VALID_TASK_STATUSES = [
  'PENDING',
  'ASSIGNED',
  'IN_PROGRESS',
  'BLOCKED',
  'COMPLETED',
  'HANDED_OFF',
  'ESCALATED',
]

// ---------------------------------------------------------------------------
// HandoffHistoryPanel — displays hand-off history for a task
// ---------------------------------------------------------------------------

function HandoffHistoryPanel({ history }) {
  if (!history || history.length === 0) {
    return <p className="task-empty">No hand-off history.</p>
  }
  return (
    <table className="task-table task-table--compact">
      <thead>
        <tr>
          <th>From</th>
          <th>To</th>
          <th>Reason</th>
          <th>By</th>
          <th>At</th>
        </tr>
      </thead>
      <tbody>
        {history.map((h, i) => (
          <tr key={i}>
            <td>{h.from_department_name || h.from_department_id || '—'}</td>
            <td>{h.to_department_name || h.to_department_id || '—'}</td>
            <td className="task-reason">{h.hand_off_reason || '—'}</td>
            <td>{h.performed_by}</td>
            <td>{formatDate(h.hand_offed_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

// ---------------------------------------------------------------------------
// TaskRow — single task with inline expand for details + hand-off history
// ---------------------------------------------------------------------------

function TaskRow({ task, isAdmin, isOfficer, onStatusUpdate, onHandoff, departmentId }) {
  const [expanded, setExpanded] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')

  const [statusValue, setStatusValue] = useState('')
  const [statusNote, setStatusNote] = useState('')
  const [statusSubmitting, setStatusSubmitting] = useState(false)
  const [statusError, setStatusError] = useState('')
  const [statusSuccess, setStatusSuccess] = useState('')

  const [handoffToDept, setHandoffToDept] = useState('')
  const [handoffToDeptName, setHandoffToDeptName] = useState('')
  const [handoffReason, setHandoffReason] = useState('')
  const [handoffSubmitting, setHandoffSubmitting] = useState(false)
  const [handoffError, setHandoffError] = useState('')
  const [handoffResult, setHandoffResult] = useState(null)

  // Authorization: officer can only act on tasks in their own department
  const canEdit = isAdmin || (isOfficer && task.department_id === departmentId)
  const isBlocked = task.status === 'BLOCKED'
  const isTerminal = ['COMPLETED', 'HANDED_OFF', 'ESCALATED'].includes(task.status)

  async function loadDetail() {
    if (detail) return
    setDetailLoading(true)
    setDetailError('')
    try {
      const data = await getTaskDetails(task.task_id)
      setDetail(data)
    } catch (err) {
      setDetailError(err.message || 'Failed to load task details')
    } finally {
      setDetailLoading(false)
    }
  }

  function handleToggle() {
    setExpanded((prev) => {
      if (!prev) loadDetail()
      return !prev
    })
  }

  async function handleStatusSubmit(e) {
    e.preventDefault()
    if (!statusValue) return
    setStatusSubmitting(true)
    setStatusError('')
    setStatusSuccess('')
    try {
      const updated = await onStatusUpdate(task.task_id, { new_status: statusValue, note: statusNote })
      setStatusSuccess(`Status updated to ${updated.status}`)
      setStatusValue('')
      setStatusNote('')
      // Refresh detail
      setDetail(null)
    } catch (err) {
      setStatusError(err.message || 'Failed to update status')
    } finally {
      setStatusSubmitting(false)
    }
  }

  async function handleHandoffSubmit(e) {
    e.preventDefault()
    if (!handoffToDept || !handoffReason) return
    setHandoffSubmitting(true)
    setHandoffError('')
    setHandoffResult(null)
    try {
      const result = await onHandoff(task.task_id, {
        to_department_id: handoffToDept,
        to_department_name: handoffToDeptName || handoffToDept,
        reason: handoffReason,
      })
      setHandoffResult(result)
      setHandoffToDept('')
      setHandoffToDeptName('')
      setHandoffReason('')
      setDetail(null)
    } catch (err) {
      setHandoffError(err.message || 'Failed to hand off task')
    } finally {
      setHandoffSubmitting(false)
    }
  }

  const prereqCount = task.prerequisite_task_ids?.length || 0

  return (
    <>
      <tr
        className={`task-row${task.is_primary ? ' task-row--primary' : ''}${isBlocked ? ' task-row--blocked' : ''}`}
      >
        <td>
          <button
            type="button"
            className="task-expand-btn"
            onClick={handleToggle}
            aria-expanded={expanded}
            aria-label={`${expanded ? 'Collapse' : 'Expand'} task ${task.task_id}`}
          >
            {expanded ? '▾' : '▸'}
          </button>
          <code className="task-id">{task.task_id}</code>
          {task.is_primary && <span className="task-badge task-badge--primary">Primary</span>}
        </td>
        <td>{task.department_name || task.department_id || '—'}</td>
        <td>
          <span className={statusBadgeClass(task.status)}>{task.status}</span>
        </td>
        <td>
          {task.deadline ? formatDate(task.deadline) : '—'}
        </td>
        <td>
          {prereqCount > 0 ? (
            <span className="task-dep-indicator" title={`Depends on: ${task.prerequisite_task_ids.join(', ')}`}>
              🔗 {prereqCount} prerequisite{prereqCount !== 1 ? 's' : ''}
            </span>
          ) : (
            <span className="task-dep-indicator task-dep-indicator--independent">Independent</span>
          )}
        </td>
        <td>{task.hand_off_count}</td>
      </tr>

      {expanded && (
        <tr className="task-detail-row">
          <td colSpan={6}>
            <div className="task-detail-panel">
              {detailLoading && <p className="task-loading">Loading…</p>}
              {detailError && <p className="task-error">{detailError}</p>}

              {detail && (
                <>
                  <div className="task-detail-meta">
                    <span>
                      <strong>Officer:</strong> {detail.assigned_officer || 'Unassigned'}
                    </span>
                    <span>
                      <strong>Assignment:</strong> {detail.officer_assignment_status || '—'}
                    </span>
                    <span>
                      <strong>Created:</strong> {formatDate(detail.created_at)}
                    </span>
                    {detail.completed_at && (
                      <span>
                        <strong>Completed:</strong> {formatDate(detail.completed_at)}
                      </span>
                    )}
                  </div>

                  {detail.prerequisite_task_ids?.length > 0 && (
                    <div className="task-detail-prereqs">
                      <strong>Prerequisites:</strong>{' '}
                      {detail.prerequisite_task_ids.join(', ')}
                    </div>
                  )}

                  <details className="task-handoff-history">
                    <summary>Hand-off history ({detail.handoff_history?.length || 0})</summary>
                    <HandoffHistoryPanel history={detail.handoff_history} />
                  </details>
                </>
              )}

              {/* Status update — only for authorized users on non-terminal tasks */}
              {canEdit && !isTerminal && (
                <form className="task-action-form" onSubmit={handleStatusSubmit}>
                  <strong>Update status</strong>
                  <div className="task-action-row">
                    <select
                      value={statusValue}
                      onChange={(e) => setStatusValue(e.target.value)}
                      disabled={statusSubmitting}
                      aria-label="New task status"
                    >
                      <option value="">Select status…</option>
                      {VALID_TASK_STATUSES.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </select>
                    <input
                      type="text"
                      value={statusNote}
                      onChange={(e) => setStatusNote(e.target.value)}
                      placeholder="Note (optional)"
                      maxLength={1000}
                      disabled={statusSubmitting}
                      aria-label="Status update note"
                    />
                    <button
                      type="submit"
                      className="task-btn task-btn--primary"
                      disabled={statusSubmitting || !statusValue}
                    >
                      {statusSubmitting ? 'Updating…' : 'Update'}
                    </button>
                  </div>
                  {statusError && <p className="task-error">{statusError}</p>}
                  {statusSuccess && <p className="task-success">{statusSuccess}</p>}
                </form>
              )}

              {/* Hand-off — only for authorized users on non-terminal tasks */}
              {canEdit && !isTerminal && !isBlocked && (
                <form className="task-action-form" onSubmit={handleHandoffSubmit}>
                  <strong>Hand off to department</strong>
                  <div className="task-action-row">
                    <input
                      type="text"
                      value={handoffToDept}
                      onChange={(e) => setHandoffToDept(e.target.value)}
                      placeholder="Department ID (e.g. D021)"
                      maxLength={50}
                      disabled={handoffSubmitting}
                      aria-label="Target department ID"
                    />
                    <input
                      type="text"
                      value={handoffToDeptName}
                      onChange={(e) => setHandoffToDeptName(e.target.value)}
                      placeholder="Department name"
                      maxLength={120}
                      disabled={handoffSubmitting}
                      aria-label="Target department name"
                    />
                  </div>
                  <div className="task-action-row">
                    <input
                      type="text"
                      value={handoffReason}
                      onChange={(e) => setHandoffReason(e.target.value)}
                      placeholder="Reason for hand-off (required)"
                      maxLength={1000}
                      disabled={handoffSubmitting}
                      style={{ flex: 1 }}
                      aria-label="Hand-off reason"
                    />
                    <button
                      type="submit"
                      className="task-btn task-btn--handoff"
                      disabled={handoffSubmitting || !handoffToDept || handoffReason.length < 5}
                    >
                      {handoffSubmitting ? 'Handing off…' : 'Hand off'}
                    </button>
                  </div>
                  {handoffError && <p className="task-error">{handoffError}</p>}
                  {handoffResult && (
                    <div
                      className={`task-handoff-result ${handoffResult.success ? 'task-handoff-result--success' : 'task-handoff-result--blocked'}`}
                    >
                      <strong>{handoffResult.success ? '✓ Handed off' : '⚠ Blocked'}</strong>{' '}
                      {handoffResult.message}
                      {handoffResult.coordination_task_id && (
                        <span className="task-escalation-indicator">
                          {' '}— Escalated to coordination: {handoffResult.coordination_task_id}
                        </span>
                      )}
                    </div>
                  )}
                </form>
              )}

              {isBlocked && (
                <p className="task-blocked-notice">
                  ⛔ This task is BLOCKED — waiting for all prerequisites to complete.
                </p>
              )}
              {task.status === 'ESCALATED' && (
                <p className="task-escalation-notice">
                  🔺 This task has been escalated to the District Grievance Coordination Cell.
                </p>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

// ---------------------------------------------------------------------------
// GrievanceTaskList — tasks for one specific grievance
// ---------------------------------------------------------------------------

function GrievanceTaskList({ grievanceId, isAdmin, departmentId }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [decomposing, setDecomposing] = useState(false)
  const [decomposeError, setDecomposeError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await listGrievanceTasks(grievanceId)
      setData(result)
    } catch (err) {
      setError(err.message || 'Failed to load tasks')
    } finally {
      setLoading(false)
    }
  }, [grievanceId])

  useEffect(() => {
    let active = true
    async function fetchData() {
      try {
        const result = await listGrievanceTasks(grievanceId)
        if (active) setData(result)
      } catch (err) {
        if (active) setError(err.message || 'Failed to load tasks')
      } finally {
        if (active) setLoading(false)
      }
    }
    fetchData()
    return () => { active = false }
  }, [grievanceId])

  async function handleDecompose() {
    setDecomposing(true)
    setDecomposeError('')
    try {
      const result = await decomposeGrievanceIntoTasks(grievanceId)
      setData(result)
    } catch (err) {
      setDecomposeError(err.message || 'Failed to decompose grievance')
    } finally {
      setDecomposing(false)
    }
  }

  async function handleStatusUpdate(taskId, payload) {
    const updated = await updateTaskStatus(taskId, payload)
    await load()
    return updated
  }

  async function handleHandoff(taskId, payload) {
    const result = await handoffTask(taskId, payload)
    await load()
    return result
  }

  if (loading) return <p className="task-loading">Loading tasks…</p>
  if (error) return <p className="task-error">{error}</p>
  if (!data) return null

  const { tasks, total_count, grievance_task_mode } = data

  return (
    <div className="task-grievance-section">
      <div className="task-section-header">
        <span>
          <strong>Task mode:</strong>{' '}
          <span className={`task-mode-badge ${grievance_task_mode === 'MULTI_TASK' ? 'task-mode-badge--multi' : 'task-mode-badge--single'}`}>
            {grievance_task_mode}
          </span>
        </span>
        <span>
          <strong>{total_count}</strong> task{total_count !== 1 ? 's' : ''}
        </span>
        {isAdmin && grievance_task_mode === 'SINGLE' && (
          <button
            type="button"
            className="task-btn task-btn--decompose"
            onClick={handleDecompose}
            disabled={decomposing}
          >
            {decomposing ? 'Decomposing…' : 'Decompose into tasks'}
          </button>
        )}
      </div>
      {decomposeError && <p className="task-error">{decomposeError}</p>}

      {total_count === 0 ? (
        <p className="task-empty">No tasks — grievance is in single-department mode.</p>
      ) : (
        <table className="task-table">
          <thead>
            <tr>
              <th>Task ID</th>
              <th>Department</th>
              <th>Status</th>
              <th>Deadline</th>
              <th>Dependencies</th>
              <th>Hand-offs</th>
            </tr>
          </thead>
          <tbody>
            {tasks.map((task) => (
              <TaskRow
                key={task.task_id}
                task={task}
                isAdmin={isAdmin}
                isOfficer={false}
                onStatusUpdate={handleStatusUpdate}
                onHandoff={handleHandoff}
                departmentId={departmentId}
              />
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// OfficerTaskQueue — officer's authorized task queue
// ---------------------------------------------------------------------------

function OfficerTaskQueue({ departmentId }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await getOfficerTaskQueue()
      setData(result)
    } catch (err) {
      setError(err.message || 'Failed to load task queue')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    async function fetchData() {
      setLoading(true)
      setError('')
      try {
        const result = await getOfficerTaskQueue()
        if (active) setData(result)
      } catch (err) {
        if (active) setError(err.message || 'Failed to load task queue')
      } finally {
        if (active) setLoading(false)
      }
    }
    fetchData()
    return () => { active = false }
  }, [])

  async function handleStatusUpdate(taskId, payload) {
    const updated = await updateOfficerTaskStatus(taskId, payload)
    await load()
    return updated
  }

  async function handleHandoff(taskId, payload) {
    const result = await handoffOfficerTask(taskId, payload)
    await load()
    return result
  }

  if (loading) return <p className="task-loading">Loading your task queue…</p>
  if (error) return <p className="task-error">{error}</p>
  if (!data) return null

  const { tasks, total_count } = data

  return (
    <div className="task-queue-section">
      <div className="task-section-header">
        <span>
          <strong>Your task queue</strong>
        </span>
        <span>
          <strong>{total_count}</strong> active task{total_count !== 1 ? 's' : ''}
        </span>
        <button
          type="button"
          className="task-btn task-btn--refresh"
          onClick={load}
        >
          Refresh
        </button>
      </div>

      {total_count === 0 ? (
        <p className="task-empty">No active tasks assigned to your department.</p>
      ) : (
        <table className="task-table">
          <thead>
            <tr>
              <th>Task ID</th>
              <th>Department</th>
              <th>Status</th>
              <th>Deadline</th>
              <th>Dependencies</th>
              <th>Hand-offs</th>
            </tr>
          </thead>
          <tbody>
            {tasks.map((task) => (
              <TaskRow
                key={task.task_id}
                task={task}
                isAdmin={false}
                isOfficer
                onStatusUpdate={handleStatusUpdate}
                onHandoff={handleHandoff}
                departmentId={departmentId}
              />
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// TaskWorkflowSection — top-level section component
// ---------------------------------------------------------------------------

export function TaskWorkflowSection({ role, departmentId }) {
  const isAdmin = role === 'ADMIN'
  const isOfficer = role === 'DEPARTMENT_OFFICER'

  // Admin: search by grievance ID; Officer: show task queue
  const [grievanceInput, setGrievanceInput] = useState('')
  const [activeGrievanceId, setActiveGrievanceId] = useState(null)

  function handleGrievanceLookup(e) {
    e.preventDefault()
    const val = grievanceInput.trim()
    if (val) setActiveGrievanceId(val)
  }

  return (
    <section className="task-workflow-section">
      <div className="task-section-title">
        <h2>Task Workflow</h2>
        <p className="task-section-subtitle">
          Multi-department task dependencies, hand-off history, and status tracking.
        </p>
      </div>

      {/* Officer queue */}
      {isOfficer && (
        <OfficerTaskQueue departmentId={departmentId} />
      )}

      {/* Admin grievance-level task view */}
      {isAdmin && (
        <>
          <form className="task-lookup-form" onSubmit={handleGrievanceLookup}>
            <label htmlFor="grievance-task-id-input">
              <strong>Look up tasks by Grievance ID</strong>
            </label>
            <div className="task-action-row">
              <input
                id="grievance-task-id-input"
                type="text"
                value={grievanceInput}
                onChange={(e) => setGrievanceInput(e.target.value)}
                placeholder="e.g. GRV-XXXXXXXX"
                maxLength={30}
                aria-label="Grievance ID"
              />
              <button
                type="submit"
                className="task-btn task-btn--primary"
                disabled={!grievanceInput.trim()}
              >
                Load tasks
              </button>
            </div>
          </form>

          {activeGrievanceId && (
            <GrievanceTaskList
              key={activeGrievanceId}
              grievanceId={activeGrievanceId}
              isAdmin
              departmentId={null}
            />
          )}
        </>
      )}

      {!isAdmin && !isOfficer && (
        <p className="task-empty">Task workflow is not available for your role.</p>
      )}
    </section>
  )
}
