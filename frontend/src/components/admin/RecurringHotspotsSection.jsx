import { useCallback, useEffect, useState } from 'react'
import { getRecurringHotspots } from '../../api/grievances'
import { formatAdminDate } from './adminUtils'

export function RecurringHotspotsSection({ onSelectGrievance }) {
  const [analysis, setAnalysis] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const loadAnalysis = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setAnalysis(await getRecurringHotspots())
    } catch (requestError) {
      setError(requestError.message || 'Unable to load recurring hotspot analysis.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    getRecurringHotspots()
      .then((result) => {
        if (active) setAnalysis(result)
      })
      .catch((requestError) => {
        if (active) {
          setError(requestError.message || 'Unable to load recurring hotspot analysis.')
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [])

  return (
    <section className="admin-section" aria-labelledby="recurring-hotspots-title">
      <div className="admin-card-head">
        <div>
          <h2 id="recurring-hotspots-title">Recurring Hotspots</h2>
          <p>Advisory patterns from time-separated reports; grievances remain independent.</p>
        </div>
        <button
          type="button"
          className="admin-btn-secondary"
          onClick={loadAnalysis}
          disabled={loading}
        >
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      <div className="admin-info-banner" role="note">
        {analysis?.notice ||
          'Analysis is read-only. Repeated reports do not verify an incident or establish a cause.'}
        {analysis && (
          <span>
            {' '}Analyzed {analysis.records_analyzed} grievances from the last {analysis.lookback_days} days.
          </span>
        )}
      </div>

      {error && <div className="admin-alert admin-alert-error" role="alert">{error}</div>}

      {loading && !analysis ? (
        <div className="admin-empty-box">Loading recurring pattern evidence…</div>
      ) : analysis?.hotspots?.length ? (
        <div className="admin-section">
          {analysis.hotspots.map((hotspot, index) => (
            <article
              className="admin-card"
              key={`${hotspot.category}:${hotspot.location}:${index}`}
            >
              <div className="admin-card-head">
                <div>
                  <h3>{hotspot.category} · {hotspot.location}</h3>
                  <p>
                    {hotspot.district_id ? `District ${hotspot.district_id} · ` : ''}
                    {hotspot.episode_count} time-separated episodes · {hotspot.report_count} reports
                    {' '}· Evidence confidence: {hotspot.confidence.toLowerCase()}
                  </p>
                </div>
              </div>

              <p>
                Recurrence period: {formatAdminDate(hotspot.recurrence_start)} –{' '}
                {formatAdminDate(hotspot.recurrence_end)}
              </p>
              <p className="admin-info-banner">{hotspot.uncertainty_notice}</p>

              <h4>Time-separated report episodes</h4>
              <ul>
                {hotspot.episodes.map((episode, episodeIndex) => (
                  <li key={`${episode.started_at}:${episodeIndex}`}>
                    {formatAdminDate(episode.started_at)} — {episode.report_count} report(s);
                    {' '}{episode.evidence_basis === 'HUMAN_CONFIRMED_INCIDENT_GROUP'
                      ? 'reports linked to one human-confirmed incident group'
                      : episode.evidence_basis === 'CONFIRMED_GROUP_WITH_NEARBY_REPORTS'
                        ? 'confirmed incident group with nearby reports'
                        : 'time window only; incident identity is unverified'}
                  </li>
                ))}
              </ul>

              <h4>Possible cause hypothesis — unverified</h4>
              {hotspot.possible_root_cause_hypotheses.map((hypothesis) => (
                <p key={hypothesis.text}>
                  {hypothesis.text} Confidence: {hypothesis.confidence.toLowerCase()}.{' '}
                  {hypothesis.basis}
                </p>
              ))}

              <h4>Preventive inspection recommendation</h4>
              {hotspot.preventive_inspection_recommendations.map((recommendation) => (
                <p key={recommendation.text}>{recommendation.text}</p>
              ))}

              <h4>Supporting grievance records</h4>
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Grievance ID</th>
                      <th>Date</th>
                      <th>Category</th>
                      <th>Location</th>
                      <th>District</th>
                    </tr>
                  </thead>
                  <tbody>
                    {hotspot.supporting_grievances.map((record) => (
                      <tr key={record.grievance_id}>
                        <td>
                          {onSelectGrievance ? (
                            <button
                              className="admin-btn-table"
                              type="button"
                              onClick={() => onSelectGrievance(record.grievance_id)}
                            >
                              {record.grievance_id}
                            </button>
                          ) : record.grievance_id}
                        </td>
                        <td><time dateTime={record.date}>{formatAdminDate(record.date)}</time></td>
                        <td>{record.category}</td>
                        <td>{record.location}</td>
                        <td>{record.district_id || 'Not recorded'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <div className="admin-empty-box">
          {analysis?.analysis_status === 'INSUFFICIENT_EVIDENCE'
            ? 'There is not enough time-separated evidence to identify a recurring pattern.'
            : 'No qualifying recurring patterns were found in this analysis window.'}
          {' '}No root cause is confirmed by this analysis.
        </div>
      )}
    </section>
  )
}
