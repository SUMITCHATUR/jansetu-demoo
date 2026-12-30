import { formatAdminDate, truncateText } from './adminUtils'

export function ActionMonitorSection({
  actionOverview,
  directory,
  loading,
  onRefresh,
  onSelectComplaint,
}) {
  const overview = actionOverview || {
    total_actions: 0,
    failed_actions_count: 0,
    pending_officer_assignments_count: 0,
    human_review_pending_count: 0,
    total_notifications_count: 0,
    directory_entries_count: 0,
    recent_actions: [],
    failed_actions: [],
    recent_notifications: [],
  }

  return (
    <div className="admin-section">
      <div className="admin-notice-banner">
        <strong>Action Agent &amp; Notification Governance:</strong> Notification events use the{' '}
        <code>DEV_MOCK_ADAPTER</code> (or configured dev webhook) and are stored in PostgreSQL;
        this prototype does not claim live SMS/email delivery. Failed actions and pending officer
        assignments are surfaced here directly from real database records.
      </div>

      <div className="admin-stats-grid">
        <div className="admin-stat-card tone-total">
          <span className="stat-label">Total Actions Executed</span>
          <strong className="stat-value">{loading ? '—' : overview.total_actions}</strong>
          <span className="stat-action">Idempotent ledger</span>
        </div>
        <div className="admin-stat-card tone-reopened">
          <span className="stat-label">Failed Actions</span>
          <strong className="stat-value">{loading ? '—' : overview.failed_actions_count}</strong>
          <span className="stat-action">Requires inspection</span>
        </div>
        <div className="admin-stat-card tone-under-review">
          <span className="stat-label">Pending Officer Assignment</span>
          <strong className="stat-value">
            {loading ? '—' : overview.pending_officer_assignments_count}
          </strong>
          <span className="stat-action">Directory needed</span>
        </div>
        <div className="admin-stat-card tone-assigned">
          <span className="stat-label">Notifications (Dev Mock)</span>
          <strong className="stat-value">
            {loading ? '—' : overview.total_notifications_count}
          </strong>
          <span className="stat-action">Recorded events</span>
        </div>
        <div className="admin-stat-card tone-registered">
          <span className="stat-label">Active Directory Officers</span>
          <strong className="stat-value">
            {loading ? '—' : overview.directory_entries_count}
          </strong>
          <span className="stat-action">Verified roster</span>
        </div>
      </div>

      {overview.failed_actions?.length > 0 && (
        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Failed Actions</h3>
              <p>Action Agent steps that exhausted bounded retries</p>
            </div>
            <button type="button" className="admin-btn-secondary" onClick={onRefresh}>
              Refresh
            </button>
          </div>
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Action</th>
                  <th>Attempts</th>
                  <th>Error Message</th>
                  <th>Updated</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {overview.failed_actions.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <code className="admin-id-code">{item.grievance_id}</code>
                    </td>
                    <td>
                      <code className="audit-action-tag">{item.action_name}</code>
                    </td>
                    <td>{item.attempt_count}</td>
                    <td className="desc-cell">{item.error_message || '—'}</td>
                    <td className="nowrap">{formatAdminDate(item.updated_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="admin-btn-table"
                        onClick={() => onSelectComplaint(item.grievance_id)}
                      >
                        Open Case
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Recent Action Execution History</h3>
            <p>Latest controlled backend tool executions from PostgreSQL</p>
          </div>
          <button
            type="button"
            className="admin-btn-secondary"
            onClick={onRefresh}
            disabled={loading}
          >
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>

        {overview.recent_actions.length === 0 ? (
          <div className="admin-empty-box">No Action Agent executions recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Action Name</th>
                  <th>Actor</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Details</th>
                  <th>Timestamp</th>
                  <th>Case</th>
                </tr>
              </thead>
              <tbody>
                {overview.recent_actions.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <code className="admin-id-code">{item.grievance_id}</code>
                    </td>
                    <td>
                      <code className="audit-action-tag">{item.action_name}</code>
                    </td>
                    <td>{item.actor}</td>
                    <td>
                      <span
                        className={`admin-badge action-status-${String(item.status).toLowerCase()}`}
                      >
                        {item.status}
                      </span>
                    </td>
                    <td>{item.attempt_count}</td>
                    <td className="desc-cell" title={item.details || item.error_message || ''}>
                      {truncateText(item.details || item.error_message, 85)}
                    </td>
                    <td className="nowrap">{formatAdminDate(item.updated_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="admin-btn-table"
                        onClick={() => onSelectComplaint(item.grievance_id)}
                      >
                        Inspect
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Notification Events (Development Adapter)</h3>
            <p>Persisted notification records emitted by Action Agent</p>
          </div>
        </div>

        {overview.recent_notifications.length === 0 ? (
          <div className="admin-empty-box">No notification events recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Recipient</th>
                  <th>Channel</th>
                  <th>Delivery Status</th>
                  <th>Message</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {overview.recent_notifications.map((n) => (
                  <tr key={n.id}>
                    <td>
                      <code className="admin-id-code">{n.grievance_id}</code>
                    </td>
                    <td>
                      <strong>{n.recipient_name}</strong>
                      <div className="subtle-meta">{n.recipient_role}</div>
                    </td>
                    <td>
                      <code className="audit-action-tag">{n.channel}</code>
                    </td>
                    <td>
                      <span className="admin-badge badge-standard">{n.delivery_status}</span>
                    </td>
                    <td className="desc-cell">{truncateText(n.message, 90)}</td>
                    <td className="nowrap">{formatAdminDate(n.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Department Directory</h3>
            <p>
              Verified officer roster used by <code>assign_officer()</code> (protected import via{' '}
              <code>POST /admin/directory/import</code>)
            </p>
          </div>
        </div>

        {!directory || directory.length === 0 ? (
          <div className="admin-empty-box">
            No Department Directory entries imported yet. Approved complaints will preserve their
            verified department and flag <code>PENDING_OFFICER_ASSIGNMENT</code>.
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Officer ID</th>
                  <th>Officer Name</th>
                  <th>Department</th>
                  <th>Jurisdiction</th>
                  <th>Role</th>
                </tr>
              </thead>
              <tbody>
                {directory.map((officer) => (
                  <tr key={officer.id}>
                    <td>
                      <code className="admin-id-code">{officer.officer_id}</code>
                    </td>
                    <td>{officer.officer_name}</td>
                    <td>{officer.department}</td>
                    <td>
                      {officer.jurisdiction && officer.jurisdiction.length > 0
                        ? officer.jurisdiction.join(', ')
                        : 'District-Wide'}
                    </td>
                    <td>{officer.role || '—'}</td>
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
