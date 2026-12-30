import { useMemo, useState } from 'react'
import {
  formatAdminDate,
  formatPolicyStatus,
  formatSensitiveFlag,
  getHumanReviewCounts,
  isHumanReviewCase,
  isPolicyFlaggedCase,
  policyStatusSlug,
  statusSlug,
  truncateText,
} from './adminUtils'

export function HumanReviewSection({
  grievances,
  masterStatus,
  loading,
  userRole = '',
  onRefresh,
  onSelectComplaint,
}) {
  const isCollector = userRole === 'COLLECTOR'
  const [queueFilter, setQueueFilter] = useState('ALL')

  const allReviewQueue = useMemo(() => grievances.filter(isHumanReviewCase), [grievances])

  const reviewCases = useMemo(() => {
    return allReviewQueue.filter((item) => {
      if (queueFilter === 'SENSITIVE') return item.sensitive === true
      if (queueFilter === 'POLICY') return isPolicyFlaggedCase(item)
      if (queueFilter === 'UNDER_REVIEW') return item.status === 'Under Review'
      return true
    })
  }, [allReviewQueue, queueFilter])

  const { sensitive: sensitiveCount, policyFlagged: policyFlaggedCount, underReview: underReviewCount } =
    getHumanReviewCounts(allReviewQueue)

  return (
    <div className="admin-section">
      <div className="admin-notice-banner">
        <strong>Policy &amp; Human Review Governance:</strong>{' '}
        {isCollector
          ? 'Minimized district review summaries; complaint narratives, evidence and sensitive details are withheld.'
          : 'Cases requiring human review remain in review without being auto-rejected or auto-closed.'}
      </div>

      {masterStatus && !masterStatus.available && (
        <div className="admin-master-banner master-missing">
          <div>
            <strong>Category Master Unavailable (MASTER_DATA_UNAVAILABLE)</strong>
            <p>{masterStatus.message}</p>
          </div>
        </div>
      )}

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Human Review Queue</h3>
            <p>
              Sensitive: <strong>{sensitiveCount}</strong> · Policy Flagged:{' '}
              <strong>{policyFlaggedCount}</strong> · Status Under Review:{' '}
              <strong>{underReviewCount}</strong>
            </p>
          </div>
          <div className="review-head-controls">
            <div className="segmented-tabs" role="group" aria-label="Filter review queue">
              <button
                type="button"
                className={queueFilter === 'ALL' ? 'active' : ''}
                onClick={() => setQueueFilter('ALL')}
              >
                All Queue ({allReviewQueue.length})
              </button>
              <button
                type="button"
                className={queueFilter === 'SENSITIVE' ? 'active' : ''}
                onClick={() => setQueueFilter('SENSITIVE')}
              >
                Sensitive ({sensitiveCount})
              </button>
              <button
                type="button"
                className={queueFilter === 'POLICY' ? 'active' : ''}
                onClick={() => setQueueFilter('POLICY')}
              >
                Policy Flagged ({policyFlaggedCount})
              </button>
              <button
                type="button"
                className={queueFilter === 'UNDER_REVIEW' ? 'active' : ''}
                onClick={() => setQueueFilter('UNDER_REVIEW')}
              >
                Under Review ({underReviewCount})
              </button>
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
        </div>

        {loading && grievances.length === 0 ? (
          <div className="admin-empty-box">Loading complaints for human review…</div>
        ) : reviewCases.length === 0 ? (
          <div className="admin-empty-box">
            <strong>No cases currently require human review.</strong>
            <p>
              There are no complaints flagged as sensitive, identity-protected, policy-unverified,
              or placed in <code>Under Review</code> status.
            </p>
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  {!isCollector && <th>Complaint Description</th>}
                  {!isCollector && <th>Location</th>}
                  {!isCollector && <th>Policy Decision</th>}
                  {!isCollector && <th>Review Reason</th>}
                  {!isCollector && <th>Flags</th>}
                  {!isCollector && <th>Review State</th>}
                  <th>Status</th>
                  <th>Submitted</th>
                  {!isCollector && <th>Action</th>}
                </tr>
              </thead>
              <tbody>
                {reviewCases.map((item) => {
                  const sens = formatSensitiveFlag(item.sensitive)
                  return (
                    <tr key={item.grievance_id}>
                      <td>
                        <code className="admin-id-code">{item.grievance_id}</code>
                      </td>
                      {!isCollector && (
                        <>
                          <td className="desc-cell" title={item.complaint_text}>
                            {truncateText(item.complaint_text, 72)}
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
                          <td className="desc-cell">{truncateText(item.review_reason, 75)}</td>
                          <td>
                            <div className="flag-stack">
                              <span className={`admin-badge badge-${sens.tone}`}>{sens.label}</span>
                              {item.identity_hiding_required && (
                                <span className="admin-badge badge-under-review">Identity Protected</span>
                              )}
                            </div>
                          </td>
                          <td>
                            <span
                              className={`admin-badge ${
                                item.requires_human_review
                                  ? 'badge-under-review'
                                  : 'badge-standard'
                              }`}
                            >
                              {item.requires_human_review ? 'Pending' : 'Not pending'}
                            </span>
                          </td>
                        </>
                      )}
                      <td>
                        <span className={`admin-badge badge-${statusSlug(item.status)}`}>
                          {item.status}
                        </span>
                      </td>
                      <td className="nowrap">{formatAdminDate(item.created_at)}</td>
                      {!isCollector && (
                        <td>
                          <button
                            type="button"
                            className="admin-btn-table"
                            onClick={() => onSelectComplaint(item.grievance_id)}
                          >
                            Review Case
                          </button>
                        </td>
                      )}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
