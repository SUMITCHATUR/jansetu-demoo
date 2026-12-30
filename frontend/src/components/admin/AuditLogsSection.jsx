import { useState } from 'react'
import { getAuditLogs } from '../../api/grievances'
import { formatAdminDate, resolveAdminError } from './adminUtils'

export function AuditLogsSection({ grievances, onSelectComplaint }) {
  const [grievanceId, setGrievanceId] = useState('')
  const [logs, setLogs] = useState([])
  const [searchedId, setSearchedId] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  async function fetchLogs(idToLoad) {
    const cleanId = idToLoad.trim()
    setError('')
    if (!cleanId) {
      setError('Please enter or select a Grievance ID.')
      return
    }
    setLoading(true)
    try {
      const data = await getAuditLogs(cleanId)
      setLogs(Array.isArray(data) ? data : [])
      setSearchedId(cleanId)
    } catch (err) {
      setLogs([])
      setSearchedId('')
      setError(resolveAdminError(err, 'Unable to fetch audit logs.'))
    } finally {
      setLoading(false)
    }
  }

  function handleSubmit(event) {
    event.preventDefault()
    fetchLogs(grievanceId)
  }

  return (
    <div className="admin-section">
      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Audit Logs Explorer</h3>
            <p>
              Inspect immutable action history via <code>GET /admin/audit-logs/&#123;grievance_id&#125;</code>
            </p>
          </div>
        </div>

        <form className="audit-search-form" onSubmit={handleSubmit}>
          <div className="audit-search-row">
            <div className="admin-filter-group search-group">
              <label htmlFor="audit-grievance-id">Grievance ID</label>
              <input
                id="audit-grievance-id"
                value={grievanceId}
                onChange={(event) => setGrievanceId(event.target.value.toUpperCase())}
                placeholder="e.g. GRV-893FCA40"
              />
            </div>

            {grievances.length > 0 && (
              <div className="admin-filter-group">
                <label htmlFor="audit-quick-pick">Quick Select from Complaints</label>
                <select
                  id="audit-quick-pick"
                  value=""
                  onChange={(event) => {
                    const selected = event.target.value
                    if (selected) {
                      setGrievanceId(selected)
                      fetchLogs(selected)
                    }
                  }}
                >
                  <option value="">Choose a Grievance ID…</option>
                  {grievances.slice(0, 25).map((item) => (
                    <option key={item.grievance_id} value={item.grievance_id}>
                      {item.grievance_id} ({item.status})
                    </option>
                  ))}
                </select>
              </div>
            )}

            <button type="submit" className="admin-btn-primary audit-fetch-btn" disabled={loading}>
              {loading ? 'Loading Logs…' : 'Load Audit Logs'}
            </button>
          </div>

          {error && (
            <div className="admin-alert admin-alert-error" role="alert">
              {error}
            </div>
          )}
        </form>

        {searchedId && (
          <div className="audit-results-header">
            <span>
              Audit trail for <code className="admin-id-code">{searchedId}</code> ({logs.length}{' '}
              entries)
            </span>
            <button
              type="button"
              className="admin-btn-secondary"
              onClick={() => onSelectComplaint(searchedId)}
            >
              Open Full Case Details
            </button>
          </div>
        )}

        {loading ? (
          <div className="admin-empty-box">Fetching audit logs…</div>
        ) : searchedId && logs.length === 0 ? (
          <div className="admin-empty-box">
            No audit log entries exist for Grievance ID <code>{searchedId}</code>.
          </div>
        ) : logs.length > 0 ? (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Performed By</th>
                  <th>Details</th>
                  <th>Timestamp</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((log) => (
                  <tr key={log.id}>
                    <td>
                      <code className="audit-action-tag">{log.action}</code>
                    </td>
                    <td>{log.performed_by || '—'}</td>
                    <td className="desc-cell">{log.details || '—'}</td>
                    <td className="nowrap">{formatAdminDate(log.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="admin-empty-box">
            Enter a Grievance ID or select one from the list above to inspect its audit history.
          </div>
        )}
      </section>
    </div>
  )
}
