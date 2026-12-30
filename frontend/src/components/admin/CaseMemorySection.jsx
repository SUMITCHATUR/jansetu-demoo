import { useState } from 'react'
import { searchCaseMemory } from '../../api/grievances'
import { formatAdminDate, resolveAdminError, truncateText } from './adminUtils'

function getHistoryBadgeClass(status) {
  if (status === 'RETRIEVED' || status === 'AVAILABLE') return 'badge-resolved'
  if (status === 'NO_MATCHING_CASES') return 'badge-under-review'
  return 'badge-reopened'
}

export function CaseMemorySection({
  caseMemoryOverview,
  loading,
  onRefresh,
  onSelectComplaint,
}) {
  const [searchQuery, setSearchQuery] = useState('')
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState('')
  const [searchResult, setSearchResult] = useState(null)

  const indexStatus = caseMemoryOverview?.index_status || {
    history_available: false,
    history_status: 'HISTORY_DATA_UNAVAILABLE',
    active_datasets: 0,
    total_historical_records: 0,
    indexed_vector_count: 0,
    sensitive_records_count: 0,
    embedding_model: 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',
    similarity_threshold: 0.35,
    top_k: 3,
    message: 'HISTORY_DATA_UNAVAILABLE: No official historical grievance dataset has been imported yet.',
  }

  const datasets = Array.isArray(caseMemoryOverview?.datasets) ? caseMemoryOverview.datasets : []
  const recentRetrievals = Array.isArray(caseMemoryOverview?.recent_retrievals)
    ? caseMemoryOverview.recent_retrievals
    : []

  async function handleSearch(event) {
    event.preventDefault()
    const trimmed = searchQuery.trim()
    if (trimmed.length < 3) {
      setSearchError('Enter at least 3 characters to run a multilingual historical search.')
      return
    }
    setSearching(true)
    setSearchError('')
    try {
      const result = await searchCaseMemory({ query_text: trimmed })
      setSearchResult(result)
    } catch (err) {
      setSearchError(resolveAdminError(err, 'Historical Case Memory search failed.'))
    } finally {
      setSearching(false)
    }
  }

  return (
    <div className="admin-section">
      <div className="admin-notice-banner">
        <strong>RAG Case Memory Governance (Advisory Only):</strong> Case Memory retrieves historical
        grievances and previous resolutions via ChromaDB + multilingual Sentence Transformers as
        supporting evidence only. Sensitive records are excluded from unprivileged queries, PII is
        masked, and official Category Master policy routing always remains under the Policy Agent.
      </div>

      <div className="admin-stats-grid">
        <div className={`admin-stat-card ${indexStatus.history_available ? 'tone-resolved' : 'tone-reopened'}`}>
          <span className="stat-label">History Index Status</span>
          <strong className="stat-value">
            {loading ? '—' : indexStatus.history_available ? 'ACTIVE' : 'UNAVAILABLE'}
          </strong>
          <span className="stat-action">{indexStatus.history_status}</span>
        </div>
        <div className="admin-stat-card tone-total">
          <span className="stat-label">Historical Records</span>
          <strong className="stat-value">
            {loading ? '—' : indexStatus.total_historical_records}
          </strong>
          <span className="stat-action">PostgreSQL authoritative</span>
        </div>
        <div className="admin-stat-card tone-assigned">
          <span className="stat-label">ChromaDB Vectors</span>
          <strong className="stat-value">
            {loading ? '—' : indexStatus.indexed_vector_count}
          </strong>
          <span className="stat-action">Threshold ≥ {indexStatus.similarity_threshold}</span>
        </div>
        <div className="admin-stat-card tone-under-review">
          <span className="stat-label">Sensitive Protected</span>
          <strong className="stat-value">
            {loading ? '—' : indexStatus.sensitive_records_count}
          </strong>
          <span className="stat-action">Excluded from public RAG</span>
        </div>
      </div>

      {!indexStatus.history_available && (
        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Historical Dataset Not Loaded (HISTORY_DATA_UNAVAILABLE)</h3>
              <p>
                No official historical grievance archive has been imported into PostgreSQL / ChromaDB yet.
              </p>
            </div>
            <button type="button" className="admin-btn-secondary" onClick={onRefresh}>
              Refresh Status
            </button>
          </div>
          <div className="admin-info-banner">
            <strong>Honest Empty State — No Fabricated Cases:</strong> JanSetu AI never synthesizes
            fake historical grievances or resolutions. Import a verified district historical archive via{' '}
            <code>POST /admin/case-memory/import</code> (requires an authorized administrator bearer session) to
            enable multilingual RAG retrieval.
          </div>
        </section>
      )}

      {/* Multilingual Semantic Search */}
      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Multilingual Historical Search</h3>
            <p>
              Search prior complaints across English, Hindi, and Marathi using{' '}
              <code>{indexStatus.embedding_model}</code>
            </p>
          </div>
        </div>

        <form className="status-update-form" onSubmit={handleSearch}>
          <div className="status-form-row">
            <div className="admin-filter-group" style={{ flex: 1 }}>
              <label htmlFor="case-memory-query">Complaint Query (EN / HI / MR)</label>
              <input
                id="case-memory-query"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder="e.g., माझ्या भागात पाणीपुरवठा बंद आहे / water supply pipe leakage..."
                disabled={searching}
              />
            </div>
            <div className="admin-filter-group" style={{ alignSelf: 'flex-end' }}>
              <button type="submit" className="admin-btn-primary" disabled={searching}>
                {searching ? 'Searching…' : 'Search Case Memory'}
              </button>
            </div>
          </div>
        </form>

        {searchError && (
          <div className="admin-alert admin-alert-error" role="alert">
            {searchError}
          </div>
        )}

        {searchResult && (
          <div className="detail-panel-card" style={{ marginTop: '14px' }}>
            <div className="detail-panel-head policy-card-head">
              <div>
                <h4>
                  Search Status: {searchResult.history_status} ({searchResult.matched_count} match
                  {searchResult.matched_count === 1 ? '' : 'es'})
                </h4>
                <p>{searchResult.message}</p>
              </div>
              <span className={`admin-badge ${getHistoryBadgeClass(searchResult.history_status)}`}>
                {searchResult.history_status}
              </span>
            </div>

            {searchResult.contextual_summary && (
              <div className="policy-reason-box">
                <span>Contextual Summary ({searchResult.summary_model || 'Advisory'})</span>
                <p>{searchResult.contextual_summary}</p>
              </div>
            )}

            {Array.isArray(searchResult.matches) && searchResult.matches.length > 0 && (
              <div className="admin-table-wrap" style={{ marginTop: '10px' }}>
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Historical ID</th>
                      <th>Similarity</th>
                      <th>Category / Location</th>
                      <th>Complaint Description (Masked)</th>
                      <th>Previous Resolution</th>
                      <th>Source Reference</th>
                    </tr>
                  </thead>
                  <tbody>
                    {searchResult.matches.map((match) => (
                      <tr key={match.historical_grievance_id}>
                        <td className="mono-cell">{match.historical_grievance_id}</td>
                        <td>
                          <strong>{(Number(match.similarity_score) * 100).toFixed(1)}%</strong>
                        </td>
                        <td>
                          {match.category || '—'}
                          <div style={{ fontSize: '12px', color: '#64748b' }}>
                            {match.location || '—'}
                          </div>
                        </td>
                        <td>{truncateText(match.complaint_details, 140)}</td>
                        <td>{match.previous_resolution ? truncateText(match.previous_resolution, 140) : '—'}</td>
                        <td className="mono-cell">{match.dataset_reference || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Imported Historical Datasets */}
      {datasets.length > 0 && (
        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Imported Historical Datasets</h3>
              <p>Authoritative raw archives preserved in PostgreSQL</p>
            </div>
          </div>
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Dataset Name</th>
                  <th>Format</th>
                  <th>Source Reference</th>
                  <th>Records</th>
                  <th>Indexed</th>
                  <th>Imported By</th>
                  <th>Loaded At</th>
                </tr>
              </thead>
              <tbody>
                {datasets.map((ds) => (
                  <tr key={ds.id}>
                    <td>
                      <strong>{ds.dataset_name}</strong>
                    </td>
                    <td>{ds.source_format.toUpperCase()}</td>
                    <td className="mono-cell">{ds.dataset_reference || '—'}</td>
                    <td>{ds.record_count}</td>
                    <td>{ds.indexed_count}</td>
                    <td>{ds.imported_by}</td>
                    <td>{formatAdminDate(ds.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Recent Case Memory Retrievals for Submitted Complaints */}
      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Recent Complaint Case Memory Retrievals</h3>
            <p>Historical precedents retrieved automatically for confirmed citizen grievances</p>
          </div>
          <button type="button" className="admin-btn-secondary" onClick={onRefresh}>
            Refresh
          </button>
        </div>

        {recentRetrievals.length === 0 ? (
          <div className="admin-info-banner">
            No complaint retrieval snapshots recorded yet. Newly confirmed grievances automatically record
            Case Memory retrieval outcomes here.
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>New Grievance ID</th>
                  <th>Retrieval Status</th>
                  <th>Matched Historical Cases</th>
                  <th>Top Similarity</th>
                  <th>Summary / Resolution Context</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {recentRetrievals.map((item) => {
                  const firstMatch = Array.isArray(item.matches) && item.matches.length > 0
                    ? item.matches[0]
                    : null
                  return (
                    <tr key={item.grievance_id}>
                      <td className="mono-cell">{item.grievance_id}</td>
                      <td>
                        <span className={`admin-badge ${getHistoryBadgeClass(item.history_status)}`}>
                          {item.history_status}
                        </span>
                      </td>
                      <td>
                        {Array.isArray(item.matches) && item.matches.length > 0
                          ? item.matches.map((m) => m.historical_grievance_id).join(', ')
                          : 'None'}
                      </td>
                      <td>
                        {firstMatch
                          ? `${(Number(firstMatch.similarity_score) * 100).toFixed(1)}%`
                          : '—'}
                      </td>
                      <td>
                        {item.contextual_summary
                          ? truncateText(item.contextual_summary, 150)
                          : firstMatch?.previous_resolution
                            ? truncateText(firstMatch.previous_resolution, 150)
                            : 'No historical matches'}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="admin-btn-link"
                          onClick={() => onSelectComplaint(item.grievance_id)}
                        >
                          View Details
                        </button>
                      </td>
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
