import { useCallback, useEffect, useState } from 'react'
import {
  getObservabilityStatus,
  getObservabilityTraces,
  runObservabilityDemo,
  verifyObservabilityExports,
} from '../../api/grievances'
import {
  TRACE_CATEGORY_LABELS,
  buildJudgeSummary,
  buildPublicJudgeDemo,
  classifyTraceCategory,
  formatMockWebhookResult,
  groupTracesByCategory,
  normalizeExportState,
} from './observabilitySummary'

function formatTime(value) {
  if (!value) return 'Not available'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Not available' : date.toLocaleString()
}

function formatDuration(value) {
  return Number.isFinite(value) ? `${Math.round(value)} ms` : 'Not available'
}

function exportBadgeClass(exportState) {
  if (exportState === 'VERIFIED') return 'observability-status-connected'
  if (exportState === 'FAILED') return 'observability-status-failed'
  return 'observability-status-missing'
}

function categoryBadgeClass(category) {
  if (category === 'REAL_GRIEVANCE') return 'observability-badge-real'
  if (category === 'SYNTHETIC_DEMO') return 'observability-badge-synthetic'
  return 'observability-badge-sla'
}

function TraceObservations({ observations = [] }) {
  if (!observations.length) {
    return <p className="admin-muted">No agent observations were recorded for this reference.</p>
  }

  return (
    <div className="admin-table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th>Observation</th>
            <th>Status</th>
            <th>Duration</th>
            <th>Safe metadata</th>
            <th>Error code</th>
          </tr>
        </thead>
        <tbody>
          {observations.map((observation, index) => (
            <tr key={`${observation.observation_id || observation.name}-${index}`}>
              <td>{observation.name}</td>
              <td>{observation.status}</td>
              <td>{formatDuration(observation.duration_ms)}</td>
              <td>
                <code className="observability-metadata">
                  {JSON.stringify(observation.metadata || {})}
                </code>
              </td>
              <td>{observation.error_code || observation.error_type || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function TraceReferenceCard({ trace }) {
  const category = classifyTraceCategory(trace)
  const exportState = normalizeExportState(trace)
  const summary = trace.summary || {}

  return (
    <article className="observability-trace" key={trace.workflow_execution_id}>
      <div className="observability-trace-header">
        <div className="observability-trace-title-row">
          <span className={`observability-badge ${categoryBadgeClass(category)}`}>
            {TRACE_CATEGORY_LABELS[category]}
          </span>
          <strong>
            {trace.grievance_id ? `${trace.grievance_id} · ` : ''}
            {trace.workflow_type}
          </strong>
          <span>{formatTime(trace.started_at)}</span>
        </div>
        <div className="observability-trace-badges">
          <span className={`observability-status ${exportBadgeClass(exportState)}`}>
            Export: {exportState}
          </span>
          <span className="observability-status observability-status-neutral">
            {trace.workflow_status}
          </span>
        </div>
      </div>

      <dl className="observability-metrics">
        <div>
          <dt>Policy Decision</dt>
          <dd>{summary.policy_decision || 'Not applicable'}</dd>
        </div>
        <div>
          <dt>Department Routing</dt>
          <dd>{summary.department_routing || 'Not applicable'}</dd>
        </div>
        <div>
          <dt>Action Agent</dt>
          <dd>{summary.action_agent_result || 'Not applicable'}</dd>
        </div>
        <div>
          <dt>Mock Webhook</dt>
          <dd>{formatMockWebhookResult(summary.mock_webhook_result)}</dd>
        </div>
        <div>
          <dt>Total Duration</dt>
          <dd>{formatDuration(trace.duration_ms)}</dd>
        </div>
      </dl>

      {trace.trace_url && (
        <a href={trace.trace_url} target="_blank" rel="noreferrer">
          Open Authorized Trace
        </a>
      )}

      <details className="observability-details">
        <summary>
          Technical Diagnostics, Spans &amp; Safe Metadata ({(trace.observations || []).length} spans)
        </summary>
        <div className="observability-details-body">
          <dl className="observability-metrics">
            <div><dt>Trace ID</dt><dd><code>{trace.trace_id}</code></dd></div>
            <div><dt>Execution ID</dt><dd><code>{trace.workflow_execution_id}</code></dd></div>
            <div><dt>AI Model</dt><dd>{trace.model_name || 'Not available'}</dd></div>
            <div><dt>Trace Label Env</dt><dd>{trace.environment || 'Not available'}</dd></div>
            <div><dt>Export Status (Raw)</dt><dd>{trace.export_status}</dd></div>
            <div><dt>Case Memory</dt><dd>{summary.case_memory_status || '—'}</dd></div>
            <div><dt>Duplicate Check</dt><dd>{summary.duplicate_detection_status || '—'}</dd></div>
            <div><dt>SLA State</dt><dd>{summary.sla_state || '—'}</dd></div>
            <div><dt>Error Code</dt><dd>{trace.error_type || 'None recorded'}</dd></div>
          </dl>
          <TraceObservations observations={trace.observations} />
        </div>
      </details>
    </article>
  )
}

export function AIObservabilitySection() {
  const [status, setStatus] = useState(null)
  const [traces, setTraces] = useState([])
  const [categorizedTraces, setCategorizedTraces] = useState(null)
  const [categoryCounts, setCategoryCounts] = useState({
    REAL_GRIEVANCE: 0,
    SYNTHETIC_DEMO: 0,
    SLA_SCHEDULER: 0,
  })
  const [uniqueTraceCounts, setUniqueTraceCounts] = useState(null)
  const [activeCategory, setActiveCategory] = useState('REAL_GRIEVANCE')
  const [demoResult, setDemoResult] = useState(null)
  const [verifyMessage, setVerifyMessage] = useState('')
  const [copiedPublicUrl, setCopiedPublicUrl] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const applyObservabilityData = useCallback((nextStatus, nextTraces) => {
    setStatus(nextStatus)
    setTraces(nextTraces.traces || [])
    setCategorizedTraces(nextTraces.categorized_traces || null)
    if (nextTraces.category_counts) {
      setCategoryCounts(nextTraces.category_counts)
    }
    if (nextTraces.unique_trace_counts) {
      setUniqueTraceCounts(nextTraces.unique_trace_counts)
    }
  }, [])

  const refresh = useCallback(async () => {
    setBusy(true)
    setError('')
    try {
      const [nextStatus, nextTraces] = await Promise.all([
        getObservabilityStatus(),
        getObservabilityTraces(),
      ])
      applyObservabilityData(nextStatus, nextTraces)
    } catch (requestError) {
      setError(requestError.message || 'Unable to load AI observability data.')
    } finally {
      setBusy(false)
    }
  }, [applyObservabilityData])

  useEffect(() => {
    let cancelled = false
    Promise.all([getObservabilityStatus(), getObservabilityTraces()])
      .then(([nextStatus, nextTraces]) => {
        if (!cancelled) {
          applyObservabilityData(nextStatus, nextTraces)
        }
      })
      .catch((requestError) => {
        if (!cancelled) {
          setError(requestError.message || 'Unable to load AI observability data.')
        }
      })
    return () => {
      cancelled = true
    }
  }, [applyObservabilityData])

  async function handleVerifyExports() {
    setBusy(true)
    setError('')
    setVerifyMessage('')
    try {
      const result = await verifyObservabilityExports()
      setVerifyMessage(
        `Export check complete: ${result.verified_count} trace(s) remotely verified on Langfuse.`
      )
      await refresh()
    } catch (requestError) {
      setError(requestError.message || 'Unable to verify Langfuse trace exports.')
    } finally {
      setBusy(false)
    }
  }

  async function runDemo() {
    setBusy(true)
    setError('')
    setDemoResult(null)
    try {
      setDemoResult(await runObservabilityDemo())
      await refresh()
    } catch (requestError) {
      setError(requestError.message || 'Synthetic observability workflow failed.')
    } finally {
      setBusy(false)
    }
  }

  const judgeSummary = buildJudgeSummary(status, traces)
  const publicJudgeDemo = buildPublicJudgeDemo(status)
  const grouped = groupTracesByCategory(traces, categorizedTraces)
  const displayedTraces =
    activeCategory === 'ALL' ? traces : grouped[activeCategory] || []

  const connection = judgeSummary.langfuseConnection
  const connectionClass =
    connection === 'CONNECTED'
      ? 'observability-status-connected'
      : connection === 'LANGFUSE_NOT_CONFIGURED'
        ? 'observability-status-missing'
        : 'observability-status-unavailable'

  const realExecCount = categoryCounts.REAL_GRIEVANCE || grouped.REAL_GRIEVANCE.length
  const syntheticExecCount = categoryCounts.SYNTHETIC_DEMO || grouped.SYNTHETIC_DEMO.length
  const slaExecCount = categoryCounts.SLA_SCHEDULER || grouped.SLA_SCHEDULER.length
  const totalCountAll = realExecCount + syntheticExecCount + slaExecCount
  const totalTracedDisplay = judgeSummary.totalTracedWorkflows ?? totalCountAll
  const uniqueCountsDisplay = uniqueTraceCounts || status?.unique_trace_counts || null

  async function handleCopyPublicLink(url) {
    if (!url || typeof navigator === 'undefined' || !navigator.clipboard) {
      return
    }
    try {
      await navigator.clipboard.writeText(url)
      setCopiedPublicUrl(true)
      setTimeout(() => setCopiedPublicUrl(false), 2500)
    } catch {
      setCopiedPublicUrl(false)
    }
  }

  return (
    <div className="admin-section ai-observability-section">
      <div className="admin-notice-banner">
        Trace metadata is privacy-filtered. Complaint text, prompts, citizen identity details,
        officer contact information, and free-form exception messages are never exported.
      </div>

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>AI Observability — Judging Summary</h3>
            <p>
              End-to-end Langfuse trace verification, policy routing, and mock action outcomes
              (Langfuse trace label: <strong>{judgeSummary.traceEnvironment}</strong>).
            </p>
          </div>
          <div className="observability-actions">
            <button type="button" className="admin-btn-secondary" onClick={refresh} disabled={busy}>
              {busy ? 'Loading…' : 'Refresh'}
            </button>
            <button
              type="button"
              className="admin-btn-secondary"
              onClick={handleVerifyExports}
              disabled={busy}
            >
              Verify Trace Export
            </button>
            <button type="button" className="admin-btn-primary" onClick={runDemo} disabled={busy}>
              Run Synthetic Workflow
            </button>
          </div>
        </div>

        {error && <div className="admin-alert admin-alert-error" role="alert">{error}</div>}
        {verifyMessage && <div className="admin-alert admin-alert-success">{verifyMessage}</div>}
        {connection === 'LANGFUSE_NOT_CONFIGURED' && (
          <div className="admin-info-banner">LANGFUSE_NOT_CONFIGURED</div>
        )}
        {connection === 'OBSERVABILITY_UNAVAILABLE' && (
          <div className="admin-alert admin-alert-error">OBSERVABILITY_UNAVAILABLE</div>
        )}

        <dl className="observability-metrics observability-summary-grid">
          <div>
            <dt>1. Langfuse Connection</dt>
            <dd>
              <span className={`observability-status ${connectionClass}`}>{connection}</span>
            </dd>
          </div>
          <div>
            <dt>2. AI Model</dt>
            <dd>{judgeSummary.aiModel}</dd>
          </div>
          <div>
            <dt>3. Total Traced Workflow Executions</dt>
            <dd>
              <strong>{totalTracedDisplay ?? 'Not available'}</strong>
              {totalCountAll > 0 && (
                <div className="admin-muted">
                  {realExecCount} Real + {syntheticExecCount} Synthetic + {slaExecCount} SLA
                  {judgeSummary.uniqueLangfuseTraces !== null
                    ? ` · ${judgeSummary.uniqueLangfuseTraces} unique Langfuse traces`
                    : ''}
                </div>
              )}
            </dd>
          </div>
          <div>
            <dt>4. Latest Real Grievance Trace</dt>
            <dd>
              {judgeSummary.latestRealGrievanceId}{' '}
              {judgeSummary.latestRealTraceId && (
                <span className={`observability-status ${exportBadgeClass(judgeSummary.latestRealExportState)}`}>
                  {judgeSummary.latestRealExportState}
                </span>
              )}
            </dd>
          </div>
          <div>
            <dt>5. Policy Decision</dt>
            <dd>{judgeSummary.policyDecision}</dd>
          </div>
          <div>
            <dt>6. Department Routing</dt>
            <dd>{judgeSummary.departmentRouting}</dd>
          </div>
          <div>
            <dt>7. Action Agent Result</dt>
            <dd>{judgeSummary.actionAgentResult}</dd>
          </div>
          <div>
            <dt>8. Mock Webhook Result</dt>
            <dd>{judgeSummary.mockWebhookResult}</dd>
          </div>
          <div>
            <dt>9. Authorized Trace (Private)</dt>
            <dd>
              {judgeSummary.openAuthorizedTraceUrl ? (
                <>
                  <a
                    className="observability-primary-link"
                    href={judgeSummary.openAuthorizedTraceUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Open Authorized Trace
                  </a>
                  <div className="admin-muted">Requires authorized Langfuse member login.</div>
                </>
              ) : (
                'Not available'
              )}
            </dd>
          </div>
        </dl>

        {publicJudgeDemo && (
          <div className="observability-public-judge-card">
            <div className="admin-card-head">
              <div>
                <div className="observability-trace-title-row">
                  <span className="observability-badge observability-badge-synthetic">
                    {publicJudgeDemo.label}
                  </span>
                  <h4>PUBLIC JUDGE DEMONSTRATION TRACE</h4>
                </div>
                <p>
                  Single sanitized synthetic trace shared publicly without Langfuse login (
                  <code>{publicJudgeDemo.grievanceId}</code>). Real grievance traces remain private.
                </p>
              </div>
              <span className={`observability-status ${exportBadgeClass(publicJudgeDemo.exportState)}`}>
                Export: {publicJudgeDemo.exportState}
              </span>
            </div>

            <dl className="observability-metrics">
              <div>
                <dt>Label</dt>
                <dd>{publicJudgeDemo.label}</dd>
              </div>
              <div>
                <dt>Workflow Result</dt>
                <dd>{publicJudgeDemo.workflowResult}</dd>
              </div>
              <div>
                <dt>Policy Decision</dt>
                <dd>{publicJudgeDemo.policyDecision}</dd>
              </div>
              <div>
                <dt>Department Routing</dt>
                <dd>{publicJudgeDemo.departmentRouting}</dd>
              </div>
              <div>
                <dt>Action Agent</dt>
                <dd>{publicJudgeDemo.actionAgentResult}</dd>
              </div>
              <div>
                <dt>Mock Webhook</dt>
                <dd>{publicJudgeDemo.mockWebhookResult}</dd>
              </div>
            </dl>

            <div className="observability-public-url-row">
              <div className="observability-public-url-box">
                <span className="observability-public-url-label">Public Trace URL</span>
                {publicJudgeDemo.publicTraceUrl ? (
                  <code>{publicJudgeDemo.publicTraceUrl}</code>
                ) : (
                  <span className="admin-muted">Not available</span>
                )}
              </div>
              {publicJudgeDemo.publicTraceUrl && (
                <div className="observability-actions">
                  <button
                    type="button"
                    className="admin-btn-secondary"
                    onClick={() => handleCopyPublicLink(publicJudgeDemo.publicTraceUrl)}
                  >
                    {copiedPublicUrl ? 'Copied!' : 'Copy Public Link'}
                  </button>
                  <a
                    className="observability-primary-link"
                    href={publicJudgeDemo.publicTraceUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Open Public Trace
                  </a>
                </div>
              )}
            </div>
          </div>
        )}

        <details className="observability-details">
          <summary>Technical Environment &amp; Export Verification Breakdown</summary>
          <div className="observability-details-body">
            <dl className="observability-metrics">
              <div><dt>Langfuse Trace Label</dt><dd>{judgeSummary.traceEnvironment}</dd></div>
              <div><dt>Langfuse SDK</dt><dd>{status?.sdk_version || 'Not available'}</dd></div>
              <div>
                <dt>Latest Real Trace ID</dt>
                <dd><code>{judgeSummary.latestRealTraceId || 'Not available'}</code></dd>
              </div>
              <div>
                <dt>Latest Real Export Verified</dt>
                <dd>{judgeSummary.traceExportVerified ? 'VERIFIED' : 'NOT VERIFIED'}</dd>
              </div>
              <div>
                <dt>Unique Langfuse Traces (All)</dt>
                <dd>
                  {judgeSummary.uniqueLangfuseTraces ?? 'Not available'}
                  {uniqueCountsDisplay &&
                    ` (${uniqueCountsDisplay.REAL_GRIEVANCE ?? 0} real + ${uniqueCountsDisplay.SYNTHETIC_DEMO ?? 0} synthetic + ${uniqueCountsDisplay.SLA_SCHEDULER ?? 0} SLA)`}
                </dd>
              </div>
              <div>
                <dt>Non-Synthetic Unique Traces</dt>
                <dd>{judgeSummary.totalNonSyntheticTraces ?? 'Not available'}</dd>
              </div>
              <div>
                <dt>Real Grievance Unique Traces</dt>
                <dd>{judgeSummary.totalRealGrievanceTraces ?? 'Not available'}</dd>
              </div>
              <div>
                <dt>Synthetic Demo Traces</dt>
                <dd>{judgeSummary.totalSyntheticTraces ?? 'Not available'}</dd>
              </div>
              <div>
                <dt>SLA Monitoring Traces</dt>
                <dd>{judgeSummary.totalSlaSchedulerTraces ?? 'Not available'}</dd>
              </div>
              <div>
                <dt>Count Basis</dt>
                <dd>
                  Workflow executions count persisted stage runs ({totalCountAll}); correlated
                  stages (intake, confirmation, grievance, officer update) share a parent Langfuse
                  trace ID ({judgeSummary.uniqueLangfuseTraces ?? '—'} unique traces).
                </dd>
              </div>
              {status?.export_counts && (
                <div>
                  <dt>Export States (All)</dt>
                  <dd>
                    VERIFIED: {status.export_counts.VERIFIED || 0} · FLUSHED:{' '}
                    {status.export_counts.FLUSHED || 0} · QUEUED:{' '}
                    {status.export_counts.QUEUED || 0} · FAILED:{' '}
                    {status.export_counts.FAILED || 0}
                  </dd>
                </div>
              )}
            </dl>
          </div>
        </details>
      </section>

      {demoResult && (
        <section className="admin-card">
          <div className="admin-card-head">
            <div>
              <h3>Synthetic Demonstration Result</h3>
              <p>
                Fixture-only workflow in a disposable in-memory database; clearly labeled synthetic.
              </p>
            </div>
            <span
              className={`observability-status ${
                demoResult.workflow_status === 'SUCCESS'
                  ? 'observability-status-connected'
                  : 'observability-status-unavailable'
              }`}
            >
              {demoResult.workflow_status}
            </span>
          </div>
          <dl className="observability-metrics">
            <div><dt>Classification</dt><dd>SYNTHETIC DEMO</dd></div>
            <div><dt>Policy Decision</dt><dd>{demoResult.policy_decision}</dd></div>
            <div><dt>Department Routing</dt><dd>{demoResult.department_routing || 'Not available'}</dd></div>
            <div><dt>Action Agent</dt><dd>{demoResult.action_agent_result || 'Not available'}</dd></div>
            <div>
              <dt>Mock Webhook</dt>
              <dd>{formatMockWebhookResult(demoResult.mock_webhook_result)}</dd>
            </div>
            <div>
              <dt>Export State</dt>
              <dd>{demoResult.export_state || normalizeExportState(demoResult.trace_export_status)}</dd>
            </div>
          </dl>
          {demoResult.trace_url && (
            <a href={demoResult.trace_url} target="_blank" rel="noreferrer">
              Open Authorized Trace
            </a>
          )}
          <details className="observability-details">
            <summary>
              Synthetic Span &amp; Latency Diagnostics ({(demoResult.observations || []).length} spans)
            </summary>
            <div className="observability-details-body">
              <dl className="observability-metrics">
                <div><dt>Trace ID</dt><dd><code>{demoResult.trace_id || 'Not created'}</code></dd></div>
                <div><dt>Model stage</dt><dd>{demoResult.model_name}</dd></div>
                <div><dt>Duplicate check</dt><dd>{demoResult.duplicate_detection_status}</dd></div>
                <div><dt>SLA state</dt><dd>{demoResult.sla_state}</dd></div>
                <div><dt>Database</dt><dd>{demoResult.database_result}</dd></div>
                <div><dt>Export (Raw)</dt><dd>{demoResult.trace_export_status}</dd></div>
              </dl>
              <TraceObservations observations={demoResult.observations} />
            </div>
          </details>
        </section>
      )}

      <section className="admin-card">
        <div className="admin-card-head">
          <div>
            <h3>Workflow Traces by Category</h3>
            <p>
              Real grievance traces, synthetic demonstration traces, and background SLA scheduler
              runs are separated for clarity. Links require authorized Langfuse access.
            </p>
          </div>
          <div className="observability-category-tabs" role="tablist" aria-label="Trace categories">
            <button
              type="button"
              role="tab"
              aria-selected={activeCategory === 'REAL_GRIEVANCE'}
              className={`observability-tab ${activeCategory === 'REAL_GRIEVANCE' ? 'is-active' : ''}`}
              onClick={() => setActiveCategory('REAL_GRIEVANCE')}
            >
              Real Grievances ({realExecCount})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeCategory === 'SYNTHETIC_DEMO'}
              className={`observability-tab ${activeCategory === 'SYNTHETIC_DEMO' ? 'is-active' : ''}`}
              onClick={() => setActiveCategory('SYNTHETIC_DEMO')}
            >
              Synthetic Demos ({syntheticExecCount})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeCategory === 'SLA_SCHEDULER'}
              className={`observability-tab ${activeCategory === 'SLA_SCHEDULER' ? 'is-active' : ''}`}
              onClick={() => setActiveCategory('SLA_SCHEDULER')}
            >
              SLA Monitoring ({slaExecCount})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeCategory === 'ALL'}
              className={`observability-tab ${activeCategory === 'ALL' ? 'is-active' : ''}`}
              onClick={() => setActiveCategory('ALL')}
            >
              All Executions ({totalCountAll})
            </button>
          </div>
        </div>
        {displayedTraces.length === 0 ? (
          <div className="admin-empty-box">
            No traces are available in this category yet.
          </div>
        ) : (
          displayedTraces.map((trace) => (
            <TraceReferenceCard trace={trace} key={trace.workflow_execution_id} />
          ))
        )}
      </section>
    </div>
  )
}
