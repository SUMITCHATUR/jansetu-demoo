import { useMemo, useState } from 'react'
import {
  STATUS_ORDER,
  formatAdminDate,
  formatEscalationTier,
  formatPolicyStatus,
  isHumanReviewCase,
  policyStatusSlug,
  statusSlug,
  truncateText,
} from './adminUtils'

function getRoutingStatus(item) {
  if (isHumanReviewCase(item)) return 'HUMAN_REVIEW'
  if (
    item.policy_status === 'APPROVED' &&
    item.department &&
    item.department !== 'Pending Policy Check'
  ) {
    return 'ASSIGNED'
  }
  return 'UNASSIGNED'
}

export function ComplaintsTable({
  grievances,
  masterStatus,
  loading,
  userRole = '',
  statusFilter,
  onStatusFilterChange,
  onRefresh,
  onSelectComplaint,
}) {
  const [searchQuery, setSearchQuery] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('ALL')
  const [departmentFilter, setDepartmentFilter] = useState('ALL')
  const [routingFilter, setRoutingFilter] = useState('ALL')

  const categories = useMemo(() => {
    const set = new Set()
    for (const item of grievances) {
      if (item.category) set.add(item.category)
    }
    return Array.from(set).sort()
  }, [grievances])

  const departments = useMemo(() => {
    const set = new Set()
    for (const item of grievances) {
      if (item.department && item.department !== 'Pending Policy Check') {
        set.add(item.department)
      }
    }
    return Array.from(set).sort()
  }, [grievances])

  const filteredGrievances = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return grievances.filter((item) => {
      if (statusFilter !== 'ALL' && item.status !== statusFilter) return false
      if (categoryFilter !== 'ALL' && item.category !== categoryFilter) return false
      const assigned = Boolean(
        item.policy_status === 'APPROVED' &&
          !isHumanReviewCase(item) &&
          item.department &&
          item.department !== 'Pending Policy Check'
      )
      if (departmentFilter === 'UNASSIGNED' && assigned) return false
      if (
        departmentFilter !== 'ALL' &&
        departmentFilter !== 'UNASSIGNED' &&
        item.department !== departmentFilter
      ) {
        return false
      }
      if (routingFilter !== 'ALL' && getRoutingStatus(item) !== routingFilter) return false
      if (q) {
        const idMatch = String(item.grievance_id || '').toLowerCase().includes(q)
        const textMatch = String(item.complaint_text || '').toLowerCase().includes(q)
        if (!idMatch && !textMatch) return false
      }
      return true
    })
  }, [grievances, searchQuery, statusFilter, categoryFilter, departmentFilter, routingFilter])

  const hasActiveFilters =
    searchQuery.trim() !== '' ||
    statusFilter !== 'ALL' ||
    categoryFilter !== 'ALL' ||
    departmentFilter !== 'ALL' ||
    routingFilter !== 'ALL'

  function clearFilters() {
    setSearchQuery('')
    onStatusFilterChange('ALL')
    setCategoryFilter('ALL')
    setDepartmentFilter('ALL')
    setRoutingFilter('ALL')
  }

  return (
    <div className="admin-section">
      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Complaint Management</h3>
            <p>
              Showing {filteredGrievances.length} of {grievances.length} records
              {(userRole === 'ADMIN' || masterStatus !== null) && (
                <>
                  {' '}· Category Master:{' '}
                  <strong>
                    {masterStatus
                      ? masterStatus.available
                        ? `Active (${masterStatus.record_count})`
                        : 'Unavailable'
                      : 'Checking…'}
                  </strong>
                </>
              )}
            </p>
          </div>
          <button
            type="button"
            className="admin-btn-primary"
            onClick={onRefresh}
            disabled={loading}
          >
            {loading ? 'Refreshing…' : 'Refresh Complaints'}
          </button>
        </div>

        <div className="admin-filters-bar">
          <div className="admin-filter-group search-group">
            <label htmlFor="admin-search">Search by Grievance ID or Description</label>
            <input
              id="admin-search"
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="e.g. GRV-893FCA40 or water supply..."
            />
          </div>

          <div className="admin-filter-group">
            <label htmlFor="admin-status-filter">Status</label>
            <select
              id="admin-status-filter"
              value={statusFilter}
              onChange={(event) => onStatusFilterChange(event.target.value)}
            >
              <option value="ALL">All Statuses</option>
              {STATUS_ORDER.map((status) => (
                <option key={status} value={status}>
                  {status}
                </option>
              ))}
            </select>
          </div>

          <div className="admin-filter-group">
            <label htmlFor="admin-category-filter">Category</label>
            <select
              id="admin-category-filter"
              value={categoryFilter}
              onChange={(event) => setCategoryFilter(event.target.value)}
            >
              <option value="ALL">All Categories</option>
              {categories.map((cat) => (
                <option key={cat} value={cat}>
                  {cat}
                </option>
              ))}
            </select>
          </div>

          <div className="admin-filter-group">
            <label htmlFor="admin-department-filter">Department</label>
            <select
              id="admin-department-filter"
              value={departmentFilter}
              onChange={(event) => setDepartmentFilter(event.target.value)}
            >
              <option value="ALL">All Departments</option>
              <option value="UNASSIGNED">Unassigned</option>
              {departments.map((department) => (
                <option key={department} value={department}>
                  {department}
                </option>
              ))}
            </select>
          </div>

          <div className="admin-filter-group">
            <label htmlFor="admin-routing-filter">Routing Status</label>
            <select
              id="admin-routing-filter"
              value={routingFilter}
              onChange={(event) => setRoutingFilter(event.target.value)}
            >
              <option value="ALL">All Routing Statuses</option>
              <option value="ASSIGNED">Assigned</option>
              <option value="UNASSIGNED">Unassigned</option>
              <option value="HUMAN_REVIEW">Human Review</option>
            </select>
          </div>

          {hasActiveFilters && (
            <button
              type="button"
              className="admin-btn-ghost clear-filters-btn"
              onClick={clearFilters}
            >
              Reset Filters
            </button>
          )}
        </div>

        {loading && grievances.length === 0 ? (
          <div className="admin-empty-box">Loading complaints from PostgreSQL…</div>
        ) : filteredGrievances.length === 0 ? (
          <div className="admin-empty-box">
            <p>
              {hasActiveFilters
                ? 'No complaints match your current search or filter criteria.'
                : 'No complaints have been registered in the database yet.'}
            </p>
            {hasActiveFilters && (
              <button type="button" className="admin-btn-secondary" onClick={clearFilters}>
                Clear Filters
              </button>
            )}
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Complaint Description</th>
                  <th>Location</th>
                  <th>Category</th>
                  <th>Subcategory</th>
                  <th>Department</th>
                  <th>Routing Status</th>
                  <th>Assigned Officer</th>
                  <th>Policy Decision</th>
                  <th>SLA Due</th>
                  <th>Current Status</th>
                  <th>Reopens</th>
                  <th>Escalation</th>
                  <th>Submission Date</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filteredGrievances.map((item) => (
                  <tr key={item.grievance_id}>
                    <td>
                      <code className="admin-id-code">{item.grievance_id}</code>
                    </td>
                    <td className="desc-cell" title={item.complaint_text}>
                      {truncateText(item.complaint_text, 78)}
                    </td>
                    <td>{item.location || '—'}</td>
                    <td>{item.category || '—'}</td>
                    <td>
                      {item.subcategory && item.category !== 'Pending Classification'
                        ? item.subcategory
                        : '—'}
                    </td>
                    <td>
                      {item.policy_status === 'APPROVED' &&
                      !isHumanReviewCase(item) &&
                      item.department &&
                      item.department !== 'Pending Policy Check'
                        ? item.department
                        : '—'}
                    </td>
                    <td>
                      {(() => {
                        const status = getRoutingStatus(item)
                        const label =
                          status === 'HUMAN_REVIEW'
                            ? 'Human Review'
                            : status === 'ASSIGNED'
                              ? 'Assigned'
                              : 'Unassigned'
                        const tone =
                          status === 'HUMAN_REVIEW'
                            ? 'badge-under-review'
                            : status === 'ASSIGNED'
                              ? 'badge-assigned'
                              : 'badge-pending'
                        return <span className={`admin-badge ${tone}`}>{label}</span>
                      })()}
                    </td>
                    <td>
                      {item.assigned_officer ? (
                        <strong>{item.assigned_officer}</strong>
                      ) : item.officer_assignment_status === 'PENDING_OFFICER_ASSIGNMENT' ? (
                        <span className="admin-badge badge-under-review">Pending Officer</span>
                      ) : item.officer_assignment_status === 'HUMAN_REVIEW_PENDING' ? (
                        <span className="admin-badge badge-pending">Human Review</span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td>
                      <span
                        className={`admin-badge policy-badge-${policyStatusSlug(
                          item.policy_status
                        )}`}
                      >
                        {formatPolicyStatus(item.policy_status)}
                      </span>
                    </td>
                    <td className="nowrap">
                      {Number(item.sla_days) > 0 &&
                      Boolean(item.due_at) &&
                      ['ON_TRACK', 'AT_RISK', 'BREACHED', 'RESOLVED'].includes(item.sla_status) ? (
                        <div className="sla-cell-compact">
                          <strong>{item.sla_days}d · {item.sla_status || 'PENDING'}</strong>
                          <small>{formatAdminDate(item.due_at)}</small>
                        </div>
                      ) : (
                        'SLA_UNAVAILABLE'
                      )}
                    </td>
                    <td>
                      <span className={`admin-badge badge-${statusSlug(item.status)}`}>
                        {item.status}
                      </span>
                    </td>
                    <td className="nowrap">
                      {(item.reopen_count || 0) > 0 ? (
                        <span
                          className="admin-badge badge-reopened"
                          title="Number of times this complaint was reopened"
                        >
                          ↻ {item.reopen_count}
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="nowrap">
                      {formatEscalationTier(item.escalation_tier) ? (
                        <span
                          className={`admin-badge esc-tier-${String(
                            item.escalation_tier
                          ).toLowerCase()}`}
                        >
                          {formatEscalationTier(item.escalation_tier)}
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="nowrap">{formatAdminDate(item.created_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="admin-btn-table"
                        onClick={() => onSelectComplaint(item.grievance_id)}
                      >
                        View Details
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
