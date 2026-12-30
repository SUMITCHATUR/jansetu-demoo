import {
  STATUS_ORDER,
  formatAdminDate,
  formatPolicyStatus,
  isHumanReviewCase,
  policyStatusSlug,
  statusSlug,
  truncateText,
} from './adminUtils'

export function OverviewSection({
  grievances,
  masterStatus,
  actionOverview,
  loading,
  userRole = '',
  onSelectComplaint,
  onNavigateSection,
  onFilterStatus,
}) {
  const isCollector = userRole === 'COLLECTOR'
  const isAdmin = userRole === 'ADMIN'
  const counts = {
    total: grievances.length,
    Registered: 0,
    Assigned: 0,
    'In Progress': 0,
    'Under Review': 0,
    Resolved: 0,
    Reopened: 0,
  }

  for (const item of grievances) {
    if (Object.hasOwn(counts, item.status)) {
      counts[item.status] += 1
    }
  }

  const statCards = [
    { key: 'total', label: isCollector ? 'Review Queue Cases' : 'Total Complaints', value: counts.total, tone: 'total', filter: 'ALL' },
    { key: 'Registered', label: 'Registered', value: counts.Registered, tone: 'registered', filter: 'Registered' },
    { key: 'Assigned', label: 'Assigned', value: counts.Assigned, tone: 'assigned', filter: 'Assigned' },
    { key: 'In Progress', label: 'In Progress', value: counts['In Progress'], tone: 'in-progress', filter: 'In Progress' },
    { key: 'Under Review', label: 'Under Review', value: counts['Under Review'], tone: 'under-review', filter: 'Under Review' },
    { key: 'Resolved', label: 'Resolved', value: counts.Resolved, tone: 'resolved', filter: 'Resolved' },
    { key: 'Reopened', label: 'Reopened', value: counts.Reopened, tone: 'reopened', filter: 'Reopened' },
  ]

  const recentGrievances = grievances.slice(0, 6)
  const reviewQueueCount = grievances.filter(isHumanReviewCase).length
  const policyApprovedCount = grievances.filter((g) => g.policy_status === 'APPROVED').length

  return (
    <div className="admin-section">
      {masterStatus && (
        <div
          className={`admin-master-banner ${
            masterStatus.available ? 'master-ready' : 'master-missing'
          }`}
        >
          <div>
            <strong>
              {masterStatus.available
                ? masterStatus.classification === 'APPLICATION_CONFIGURED_EVALUATION'
                  ? `Application-Configured Evaluation Policy Active (${masterStatus.record_count} entries · Not Official Government Policy)`
                  : `Category Master Active (${masterStatus.record_count} validated entries)`
                : 'Category Master Data Unavailable (MASTER_DATA_UNAVAILABLE)'}
            </strong>
            <p>
              {masterStatus.evaluation_notice || masterStatus.message}
              {masterStatus.jurisdictions?.length > 0 && (
                <>
                  {' '}
                  · Evaluation Jurisdiction: <strong>{masterStatus.jurisdictions.join(', ')}</strong>
                </>
              )}
              {masterStatus.judging_sla_days ? (
                <>
                  {' '}
                  · SLA Target: <strong>{masterStatus.judging_sla_days} day(s)</strong> (APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA)
                </>
              ) : null}
            </p>
          </div>
          {masterStatus.available && masterStatus.filename && (
            <span className="master-file-tag">
              {masterStatus.dataset_source
                ? `${masterStatus.dataset_source} v${masterStatus.dataset_version || '1.0.0'}`
                : `${masterStatus.filename} (${masterStatus.source_format?.toUpperCase()})`}
            </span>
          )}
        </div>
      )}

      <div className="admin-stats-grid">
        {statCards.map((card) => (
          <button
            key={card.key}
            type="button"
            className={`admin-stat-card tone-${card.tone}`}
            onClick={() => {
              if (isCollector && card.filter !== 'ALL') return
              onFilterStatus(card.filter)
              onNavigateSection(isCollector ? 'human-review' : 'complaints')
            }}
          >
            <span className="stat-label">{card.label}</span>
            <strong className="stat-value">{loading ? '—' : card.value}</strong>
            <span className="stat-action">View queue →</span>
          </button>
        ))}
      </div>

      {isCollector && (
        <div className="admin-info-banner" role="note">
          Collector overview counts reflect the human-review queue only — district cases flagged
          for review. District-wide grievance totals and SLA status are under SLA Monitoring.
        </div>
      )}

      <div className="admin-overview-panels">
        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Status Breakdown</h3>
              <p>
                {isCollector
                  ? 'Status distribution within the human-review queue'
                  : 'Live distribution calculated directly from PostgreSQL'}
              </p>
            </div>
          </div>
          {grievances.length === 0 ? (
            <p className="admin-muted-empty">
              {loading ? 'Loading grievance records…' : 'No grievances registered yet.'}
            </p>
          ) : (
            <div className="status-bars">
              {STATUS_ORDER.map((status) => {
                const count = counts[status] || 0
                const pct = counts.total > 0 ? Math.round((count / counts.total) * 100) : 0
                return (
                  <div key={status} className="status-bar-row">
                    <div className="status-bar-meta">
                      <span className={`admin-badge badge-${statusSlug(status)}`}>{status}</span>
                      <span>
                        {count} ({pct}%)
                      </span>
                    </div>
                    <div className="status-bar-track">
                      <div
                        className={`status-bar-fill fill-${statusSlug(status)}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Policy &amp; Operations Summary</h3>
              <p>Deterministic Policy Agent routing &amp; workload indicators</p>
            </div>
          </div>
          <div className="ops-summary-list">
            <div className="ops-summary-item">
              <div>
                <strong>Policy Approved Cases</strong>
                <p>Validated against Category Master &amp; jurisdiction rules</p>
              </div>
              <span className="ops-metric-pill">{policyApprovedCount} approved</span>
            </div>
            {(isAdmin || isCollector) && (
              <div className="ops-summary-item">
                <div>
                  <strong>Human Review Queue</strong>
                  <p>Sensitive, unverified, or master-unavailable cases</p>
                </div>
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={() => onNavigateSection('human-review')}
                >
                  {reviewQueueCount} cases
                </button>
              </div>
            )}
            {isAdmin && (
              <div className="ops-summary-item">
                <div>
                  <strong>Pending Officer Assignments</strong>
                  <p>Approved cases awaiting Department Directory officer match</p>
                </div>
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={() => onNavigateSection('actions')}
                >
                  {actionOverview?.pending_officer_assignments_count ?? 0} pending
                </button>
              </div>
            )}
            {isAdmin && (
              <div className="ops-summary-item">
                <div>
                  <strong>Failed Action Executions</strong>
                  <p>Action Agent tool failures requiring recovery</p>
                </div>
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={() => onNavigateSection('actions')}
                >
                  {actionOverview?.failed_actions_count ?? 0} failed
                </button>
              </div>
            )}
            <div className="ops-summary-item">
              <div>
                <strong>Active Resolution Backlog</strong>
                <p>All unresolved grievances in PostgreSQL</p>
              </div>
              <span className="ops-metric-pill">
                {counts.total - counts.Resolved} open
              </span>
            </div>
          </div>
        </section>
      </div>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Latest Registered Grievances</h3>
            <p>Most recent citizen submissions with Policy Agent status</p>
          </div>
          {!isCollector && (
            <button
              type="button"
              className="admin-btn-secondary"
              onClick={() => onNavigateSection('complaints')}
            >
              Open All Complaints
            </button>
          )}
        </div>

        {isCollector ? (
          <div className="admin-empty-box">
            Collector overview displays district monitoring totals only. Full grievance narratives and detail records are withheld.
          </div>
        ) : recentGrievances.length === 0 ? (
          <div className="admin-empty-box">
            {loading ? 'Fetching complaints from backend…' : 'No grievance records found in database.'}
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Complaint Description</th>
                  <th>Department</th>
                  <th>Location</th>
                  <th>Policy Decision</th>
                  <th>Current Status</th>
                  <th>Submitted</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {recentGrievances.map((item) => (
                  <tr key={item.grievance_id}>
                    <td>
                      <code className="admin-id-code">{item.grievance_id}</code>
                    </td>
                    <td>{truncateText(item.complaint_text, 70)}</td>
                    <td>
                      {item.department && item.department !== 'Pending Policy Check'
                        ? item.department
                        : '—'}
                    </td>
                    <td>{item.location || '—'}</td>
                    <td>
                      <span
                        className={`admin-badge policy-badge-${policyStatusSlug(
                          item.policy_status
                        )}`}
                      >
                        {formatPolicyStatus(item.policy_status)}
                      </span>
                    </td>
                    <td>
                      <span className={`admin-badge badge-${statusSlug(item.status)}`}>
                        {item.status}
                      </span>
                    </td>
                    <td className="nowrap">{formatAdminDate(item.created_at)}</td>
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
    </div>
  )
}
