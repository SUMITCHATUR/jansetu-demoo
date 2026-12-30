import { useCallback, useEffect, useState } from 'react'
import {
  adminListGrievances,
  getSlaAlerts,
  getSlaEscalations,
  getSlaOverview,
} from '../../api/grievances'
import { BridgeMark } from '../BridgeMark'
import { formatAdminDate, resolveAdminError } from './adminUtils'

function metricCards(overview) {
  const counts = overview?.counts || {}
  return [
    { label: 'Active complaints', value: overview?.active_grievances_count ?? 0 },
    { label: 'Total complaints', value: overview?.total_grievances_count ?? 0 },
    { label: 'Verified SLA cases', value: overview?.active_verified_sla_count ?? 0 },
    ...Object.entries(counts).map(([label, value]) => ({
      label: label.replaceAll('_', ' '),
      value,
    })),
  ]
}

export function CollectorDashboard({ user, onLogout, onNavigateCitizen }) {
  const [reviews, setReviews] = useState([])
  const [overview, setOverview] = useState(null)
  const [alerts, setAlerts] = useState([])
  const [escalations, setEscalations] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [reviewRows, slaOverview, slaAlerts, slaEscalations] = await Promise.all([
        adminListGrievances(),
        getSlaOverview(),
        getSlaAlerts(),
        getSlaEscalations(),
      ])
      setReviews(Array.isArray(reviewRows) ? reviewRows : [])
      setOverview(slaOverview)
      setAlerts(Array.isArray(slaAlerts) ? slaAlerts : [])
      setEscalations(Array.isArray(slaEscalations) ? slaEscalations : [])
    } catch (requestError) {
      setError(resolveAdminError(requestError, 'Unable to load district monitoring data.'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    Promise.resolve().then(() => {
      if (active) loadData()
    })
    return () => {
      active = false
    }
  }, [loadData])

  const cards = metricCards(overview)
  return (
    <div className="admin-shell">
      <aside className="admin-sidebar">
        <div className="admin-brand">
          <BridgeMark className="admin-brand-mark" />
          <div>
            <strong>JanSetu AI</strong>
            <span>Collector Monitoring</span>
          </div>
        </div>
        <div className="admin-demo-pill">
          <strong>District overview</strong>
          <span>Aggregate and review-only access</span>
        </div>
        <div className="admin-sidebar-footer">
          <a
            href="/"
            className="admin-portal-switch"
            onClick={(event) => {
              event.preventDefault()
              onNavigateCitizen()
            }}
          >
            ← JanSetu Citizen Portal
          </a>
        </div>
      </aside>
      <div className="admin-main-wrap">
        <header className="admin-topbar">
          <div className="admin-topbar-left">
            <div>
              <span className="admin-breadcrumb">JANSETU AI · COLLECTOR</span>
              <h1>District Monitoring</h1>
              <p>{user.username}</p>
            </div>
          </div>
          <div className="admin-topbar-right">
            <button type="button" className="admin-btn-secondary" onClick={loadData} disabled={loading}>
              {loading ? 'Syncing…' : 'Refresh'}
            </button>
            <button type="button" className="admin-btn-secondary" onClick={onLogout}>
              Sign out
            </button>
          </div>
        </header>
        <main className="admin-content">
          {error && <div className="admin-alert admin-alert-error" role="alert">{error}</div>}
          {loading && !overview ? (
            <div className="admin-empty-box" role="status">Loading district summaries…</div>
          ) : (
            <>
              <section className="admin-section">
                <header className="admin-section-header">
                  <div>
                    <h2>District-wide SLA summary</h2>
                    <p>Aggregated monitoring; individual grievance details are not shown here.</p>
                  </div>
                </header>
                <div className="admin-metric-grid">
                  {cards.map((card) => (
                    <article className="admin-metric-card" key={card.label}>
                      <span>{card.label}</span>
                      <strong>{card.value}</strong>
                    </article>
                  ))}
                </div>
                {Array.isArray(overview?.department_workload) && overview.department_workload.length > 0 && (
                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr><th>Department</th><th>Total</th><th>On track</th><th>At risk</th><th>Breached</th></tr>
                      </thead>
                      <tbody>
                        {overview.department_workload.map((department) => (
                          <tr key={department.department}>
                            <td>{department.department}</td>
                            <td>{department.total}</td>
                            <td>{department.ON_TRACK || 0}</td>
                            <td>{department.AT_RISK || 0}</td>
                            <td>{department.BREACHED || 0}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <section className="admin-section">
                <header className="admin-section-header">
                  <div>
                    <h2>Human review queue</h2>
                    <p>Minimized review summaries. Complaint narratives, evidence, and actions are withheld.</p>
                  </div>
                  <strong>{reviews.length} cases</strong>
                </header>
                {reviews.length ? (
                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr><th>Grievance</th><th>Category</th><th>Department</th><th>Status</th><th>Received</th></tr>
                      </thead>
                      <tbody>
                        {reviews.map((item) => (
                          <tr key={item.grievance_id}>
                            <td>{item.grievance_id}</td>
                            <td>{item.category || '—'}</td>
                            <td>{item.department || 'Unassigned'}</td>
                            <td>{item.status || '—'}</td>
                            <td>{formatAdminDate(item.created_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : <p className="admin-empty-box">No cases currently require human review.</p>}
              </section>

              <section className="admin-section">
                <header className="admin-section-header">
                  <div><h2>SLA alerts and escalations</h2></div>
                </header>
                <div className="admin-metric-grid">
                  <article className="admin-metric-card">
                    <span>Aggregated alerts</span><strong>{alerts.length}</strong>
                  </article>
                  <article className="admin-metric-card">
                    <span>Aggregated escalations</span><strong>{escalations.length}</strong>
                  </article>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead><tr><th>Department</th><th>Type</th><th>Status</th><th>Count</th></tr></thead>
                    <tbody>
                      {[...alerts, ...escalations].map((item, index) => (
                        <tr key={`${item.department}-${item.alert_type || item.escalation_type}-${index}`}>
                          <td>{item.department || 'District'}</td>
                          <td>{item.alert_type || item.escalation_type || 'Escalation'}</td>
                          <td>{item.alert_status || item.status || '—'}</td>
                          <td>{item.count ?? 1}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </>
          )}
        </main>
      </div>
    </div>
  )
}
