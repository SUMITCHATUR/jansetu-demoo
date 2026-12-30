import { useCallback, useMemo, useState } from 'react'
import {
  acknowledgeSlaAlert,
  evaluateSlaNow,
  getSlaAlerts,
  getSlaEscalations,
  getSlaOverview,
} from '../../api/grievances'
import {
  getSlaAlertRows,
  getSlaEscalationRows,
} from './adminUtils'

const EMPTY_OVERVIEW = {
  counts: {},
  grievances: [],
  departments: [],
  historical_statistics: {
    status: 'HISTORICAL_DATA_UNAVAILABLE',
    category_comparisons: [],
    department_comparisons: [],
  },
}

function formatDate(value, timeZone) {
  if (!value) return 'Not available'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Not available'
  return new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone,
  }).format(date)
}

function formatRemaining(seconds) {
  if (seconds === null || seconds === undefined) return 'Not available'
  const remaining = Math.abs(seconds)
  const days = Math.floor(remaining / 86400)
  const hours = Math.floor((remaining % 86400) / 3600)
  const minutes = Math.floor((remaining % 3600) / 60)
  const value = days ? `${days}d ${hours}h` : `${hours}h ${minutes}m`
  return seconds < 0 ? `${value} overdue` : `${value} remaining`
}

function metricLabel(status) {
  return status.replace(/_/g, ' ').toLowerCase()
}

function SlaMonitoringSection({ userRole = '' }) {
  const isCollector = userRole === 'COLLECTOR'
  const isAdmin = userRole === 'ADMIN'
  const [department, setDepartment] = useState('')
  const [grievanceStatus, setGrievanceStatus] = useState('')
  const [riskLevel, setRiskLevel] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [overview, setOverview] = useState(EMPTY_OVERVIEW)
  const [alerts, setAlerts] = useState([])
  const [escalations, setEscalations] = useState([])
  const [timezone, setTimezone] = useState('Asia/Kolkata')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const filters = useMemo(() => ({
    department: department || undefined,
    status: grievanceStatus || undefined,
    risk_level: riskLevel || undefined,
    date_from: dateFrom ? `${dateFrom}T00:00:00` : undefined,
    date_to: dateTo ? `${dateTo}T23:59:59` : undefined,
  }), [dateFrom, dateTo, department, grievanceStatus, riskLevel])

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [nextOverview, nextAlerts, nextEscalations] = await Promise.all([
        getSlaOverview(filters),
        getSlaAlerts(filters),
        getSlaEscalations(filters),
      ])
      setOverview(nextOverview)
      setAlerts(nextAlerts)
      setEscalations(nextEscalations)
      setTimezone(nextOverview.display_timezone || 'Asia/Kolkata')
    } catch (requestError) {
      setError(requestError.message || 'Unable to load SLA monitoring data.')
    } finally {
      setLoading(false)
    }
  }, [filters])

  const runEvaluation = async () => {
    setLoading(true)
    setError('')
    try {
      await evaluateSlaNow()
      await loadData()
    } catch (requestError) {
      setError(requestError.message || 'Unable to evaluate SLA status.')
      setLoading(false)
    }
  }

  const acknowledge = async (alertId) => {
    setLoading(true)
    setError('')
    try {
      await acknowledgeSlaAlert(alertId)
      await loadData()
    } catch (requestError) {
      setError(requestError.message || 'Unable to acknowledge the alert.')
      setLoading(false)
    }
  }

  const departments = overview.departments || []
  const departmentWorkload = overview.department_workload || []
  const metrics = overview.counts || {}
  const historical = overview.historical_statistics || EMPTY_OVERVIEW.historical_statistics
  const alertRows = getSlaAlertRows(alerts, isCollector)
  const escalationRows = getSlaEscalationRows(escalations, isCollector)

  return (
    <section className="admin-section sla-monitoring-section">
      <header className="admin-section-header">
        <div>
          <h2>SLA Monitoring</h2>
          <p>Policy-verified deadlines, rule-based risk status, alerts, and escalations.</p>
        </div>
      </header>

      <div className="sla-access-panel">
        <button type="button" className="admin-button primary" onClick={loadData} disabled={loading}>
          {loading ? 'Loading...' : 'Load SLA data'}
        </button>
        {isAdmin && (
          <button type="button" className="admin-button" onClick={runEvaluation} disabled={loading}>
            Evaluate now
          </button>
        )}
        {isCollector && (
          <span className="admin-muted-empty">Read-only district monitoring</span>
        )}
      </div>

      <p className="sla-method-note">
        {overview.sla_policy_label && (
          <>
            <strong>{overview.sla_policy_label}</strong>
            {overview.configured_judging_sla_days
              ? ` (Configured Evaluation Target: ${overview.configured_judging_sla_days} day(s)). `
              : '. '}
          </>
        )}
        SLA scores are deterministic rule evaluations, not calibrated predictions. Deadline convention:
        {' '}{overview.day_convention || 'calendar days'}; displayed in {timezone}.
      </p>

      {error && <div className="admin-alert error" role="alert">{error}</div>}

      <div className="sla-filters">
        <label>
          Department
          <select value={department} onChange={(event) => setDepartment(event.target.value)}>
            <option value="">All departments</option>
            {departments.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label>
          Grievance status
          <select value={grievanceStatus} onChange={(event) => setGrievanceStatus(event.target.value)}>
            <option value="">All statuses</option>
            {['Pending', 'Under Review', 'Assigned', 'In Progress', 'Resolved', 'Reopened'].map((status) => (
              <option key={status} value={status}>{status}</option>
            ))}
          </select>
        </label>
        <label>
          SLA risk
          <select value={riskLevel} onChange={(event) => setRiskLevel(event.target.value)}>
            <option value="">All SLA statuses</option>
            {['AT_RISK', 'BREACHED'].map((status) => (
              <option key={status} value={status}>{metricLabel(status)}</option>
            ))}
          </select>
        </label>
        <label>
          Due from
          <input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} />
        </label>
        <label>
          Due to
          <input type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} />
        </label>
        <button type="button" className="admin-button" onClick={loadData} disabled={loading}>Apply filters</button>
      </div>

      <div className="sla-metric-grid">
        {Object.entries(metrics).map(([status, count]) => (
          <article className="sla-metric-card" key={status}>
            <span>{metricLabel(status)}</span>
            <strong>{count}</strong>
          </article>
        ))}
        {!Object.keys(metrics).length && <p>Load SLA data to view status totals.</p>}
      </div>

      <div className="sla-panel">
        <h3>{isCollector ? 'District SLA summary' : 'Grievance deadlines'}</h3>
        {isCollector ? (
          <p>District monitoring shows aggregate alerts and workload, not individual grievance deadlines.</p>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Department</th>
                  <th>Grievance status</th>
                  <th>SLA status</th>
                  <th>Due at</th>
                  <th>Time remaining</th>
                  <th>Historical risk</th>
                </tr>
              </thead>
              <tbody>
                {(overview.grievances || []).map((item) => (
                  <tr key={item.grievance_id}>
                    <td>{item.grievance_id}</td>
                    <td>{item.department || 'Unassigned'}</td>
                    <td>{item.grievance_status}</td>
                    <td><span className={`sla-status sla-status-${(item.sla_status || '').toLowerCase()}`}>{metricLabel(item.sla_status || 'SLA_UNAVAILABLE')}</span></td>
                    <td>{formatDate(item.due_at, timezone)}</td>
                    <td>{formatRemaining(item.time_remaining_seconds)}</td>
                    <td>
                      {item.historical_risk?.status === 'AVAILABLE' ? (
                        <span
                          className={`sla-status sla-risk-${(item.historical_risk.assessment || '').toLowerCase()}`}
                          title={item.historical_risk.explanation || item.historical_risk.basis}
                        >
                          {item.historical_risk.assessment === 'INSUFFICIENT_HISTORY'
                            ? 'LOW EVIDENCE'
                            : item.historical_risk.assessment}
                        </span>
                      ) : (
                        <span
                          className="sla-status sla-risk-na"
                          title={item.historical_risk?.reason || item.historical_risk?.basis || 'Historical risk context unavailable.'}
                        >
                          {item.historical_risk?.status === 'NOT_APPLICABLE' ? 'N/A' : '—'}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
                {!overview.grievances?.length && (
                  <tr><td colSpan="7">No grievance records match these filters, or SLA data has not been loaded.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="sla-panel">
        <h3>Department workload</h3>
        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr><th>Department</th><th>Total</th><th>On track</th><th>At risk</th><th>Breached</th><th>Resolved</th><th>SLA unavailable</th></tr>
            </thead>
            <tbody>
              {departmentWorkload.map((item) => (
                <tr key={item.department}>
                  <td>{item.department}</td>
                  <td>{item.total}</td>
                  <td>{item.ON_TRACK || 0}</td>
                  <td>{item.AT_RISK || 0}</td>
                  <td>{item.BREACHED || 0}</td>
                  <td>{item.RESOLVED || 0}</td>
                  <td>{item.SLA_UNAVAILABLE || 0}</td>
                </tr>
              ))}
              {!departmentWorkload.length && <tr><td colSpan="7">No department workload data is available.</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      <div className="sla-panel">
        <h3>Alerts</h3>
        <div className="admin-table-wrap">
          {isCollector ? (
            <table className="admin-table">
              <thead>
                <tr><th>Department</th><th>Alert</th><th>Status</th><th>Count</th></tr>
              </thead>
              <tbody>
                {alertRows.map((alert) => (
                  <tr key={alert.key}>
                    <td>{alert.department}</td>
                    <td>{alert.alertType}</td>
                    <td>{alert.alertStatus}</td>
                    <td>{alert.count}</td>
                  </tr>
                ))}
                {!alertRows.length && <tr><td colSpan="4">No SLA alerts for these filters.</td></tr>}
              </tbody>
            </table>
          ) : (
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance ID</th>
                  <th>Department</th>
                  <th>Alert</th>
                  <th>Created</th>
                  <th>Delivery</th>
                  <th>Review status</th>
                  <th>Officer action</th>
                </tr>
              </thead>
              <tbody>
                {alertRows.map((alert) => (
                  <tr key={alert.key}>
                    <td>{alert.grievanceId}</td>
                    <td>{alert.department}</td>
                    <td>{alert.alertType}</td>
                    <td>{formatDate(alert.createdAt, timezone)}</td>
                    <td>{alert.notificationStatus}</td>
                    <td>{alert.acknowledgedAt ? `Acknowledged by ${alert.acknowledgedBy}` : 'Pending review'}</td>
                    <td>
                      {!alert.acknowledgedAt && (
                        <button type="button" className="admin-button" onClick={() => acknowledge(alert.id)} disabled={loading}>
                          Acknowledge
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {!alertRows.length && <tr><td colSpan="7">No SLA alerts for these filters.</td></tr>}
              </tbody>
            </table>
          )}
        </div>
        <div className="admin-table-wrap" style={{ marginTop: '12px' }}>
          <table className="admin-table">
            <thead>
              <tr><th>Department</th><th>Historical average (days)</th><th>Historical cases</th><th>Over configured SLA</th></tr>
            </thead>
            <tbody>
              {(historical.department_comparisons || []).map((item) => (
                <tr key={item.department}>
                  <td>{item.department}</td>
                  <td>{item.average_historical_resolution_days ?? '-'}</td>
                  <td>{item.sample_count}</td>
                  <td>{item.records_over_configured_sla}</td>
                </tr>
              ))}
              {!historical.department_comparisons?.length && <tr><td colSpan="4">No comparable historical departments.</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      <div className="sla-panel">
        <h3>Escalation history</h3>
        <div className="admin-table-wrap">
          {isCollector ? (
            <table className="admin-table">
              <thead>
                <tr><th>Department</th><th>Level</th><th>Status</th><th>Count</th></tr>
              </thead>
              <tbody>
                {escalationRows.map((item) => (
                  <tr key={item.key}>
                    <td>{item.department}</td>
                    <td>{item.escalationLevel}</td>
                    <td>{item.notificationStatus}</td>
                    <td>{item.count}</td>
                  </tr>
                ))}
                {!escalationRows.length && <tr><td colSpan="4">No escalations for these filters.</td></tr>}
              </tbody>
            </table>
          ) : (
            <table className="admin-table">
              <thead>
                <tr><th>Grievance ID</th><th>Action result</th><th>Level</th><th>Created</th><th>Delivery</th></tr>
              </thead>
              <tbody>
                {escalationRows.map((item) => (
                  <tr key={item.key}>
                    <td>{item.grievanceId}</td>
                    <td>{item.actionResult}</td>
                    <td>{item.escalationLevel}</td>
                    <td>{formatDate(item.createdAt, timezone)}</td>
                    <td>{item.notificationStatus}</td>
                  </tr>
                ))}
                {!escalationRows.length && <tr><td colSpan="5">No escalations for these filters.</td></tr>}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="sla-panel">
        <h3>Historical SLA comparisons</h3>
        {historical.status === 'HISTORICAL_DATA_UNAVAILABLE' ? (
          <p>
            {historical.message ||
              'Historical comparison is unavailable because no official historical grievance dataset is configured. Live grievance monitoring remains active.'}
          </p>
        ) : (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr><th>Category</th><th>Configured SLA (days)</th><th>Historical average (days)</th><th>Historical cases</th></tr>
                </thead>
                <tbody>
                  {(historical.category_comparisons || []).map((item) => (
                    <tr key={item.category}>
                      <td>{item.category}</td>
                      <td>{item.configured_sla_days ?? '-'}</td>
                      <td>{item.average_historical_resolution_days ?? '-'}</td>
                      <td>{item.sample_count}</td>
                    </tr>
                  ))}
                  {!historical.category_comparisons?.length && <tr><td colSpan="4">No comparable historical categories.</td></tr>}
                </tbody>
              </table>
            </div>
            <p>
              Historical delays: {historical.historical_delayed_count ?? 0} of {historical.historical_case_count ?? 0} cases.
              {' '}Average actual resolution time: {historical.historical_average_days ?? '-'} days.
            </p>
          </>
        )}
      </div>
    </section>
  )
}

export { SlaMonitoringSection }
export default SlaMonitoringSection
