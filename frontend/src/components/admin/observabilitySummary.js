export const TRACE_CATEGORY_LABELS = {
  REAL_GRIEVANCE: 'Real Grievance',
  SYNTHETIC_DEMO: 'Synthetic Demo',
  SLA_SCHEDULER: 'SLA Monitoring',
}

export function normalizeExportState(traceOrStatus) {
  if (!traceOrStatus) return 'QUEUED'
  if (typeof traceOrStatus === 'object') {
    if (traceOrStatus.export_state) return traceOrStatus.export_state
    return normalizeExportState(traceOrStatus.export_status)
  }
  if (traceOrStatus === 'REMOTE_VERIFIED' || traceOrStatus === 'VERIFIED') return 'VERIFIED'
  if (traceOrStatus === 'FLUSH_ATTEMPTED' || traceOrStatus === 'FLUSHED') return 'FLUSHED'
  if (traceOrStatus === 'FAILED') return 'FAILED'
  return 'QUEUED'
}

export function classifyTraceCategory(trace) {
  if (!trace) return 'REAL_GRIEVANCE'
  if (trace.trace_category && TRACE_CATEGORY_LABELS[trace.trace_category]) {
    return trace.trace_category
  }
  if (trace.synthetic || trace.workflow_type === 'synthetic_demo') {
    return 'SYNTHETIC_DEMO'
  }
  if (trace.workflow_type === 'sla_scheduler' || trace.workflow_type === 'sla_manual') {
    return 'SLA_SCHEDULER'
  }
  return 'REAL_GRIEVANCE'
}

export function formatMockWebhookResult(mockWebhookResult) {
  if (!mockWebhookResult) return 'Not executed'
  if (typeof mockWebhookResult === 'string') return mockWebhookResult
  const status = mockWebhookResult.status || 'UNKNOWN'
  const receipt = mockWebhookResult.receipt_id
  return receipt ? `${status} (${receipt})` : status
}

export function pickLatestRealGrievanceTrace(status, traces = []) {
  if (status?.latest_real_grievance_trace) {
    return status.latest_real_grievance_trace
  }
  return (
    traces.find(
      (trace) =>
        classifyTraceCategory(trace) === 'REAL_GRIEVANCE' &&
        (trace.workflow_type === 'grievance' || trace.workflow_type === 'grievance_evaluation')
    ) ||
    traces.find((trace) => classifyTraceCategory(trace) === 'REAL_GRIEVANCE') ||
    null
  )
}

export function buildJudgeSummary(status, traces = []) {
  const latestReal = pickLatestRealGrievanceTrace(status, traces)
  const summary = latestReal?.summary || {}
  const executionCounts = status?.workflow_execution_counts || {}
  const uniqueCounts = status?.unique_trace_counts || {}
  return {
    langfuseConnection: status?.status || 'Not checked',
    traceEnvironment: status?.environment || 'Not available',
    aiModel: status?.model_name || latestReal?.model_name || 'Not available',
    totalTracedWorkflows: status?.total_traced_workflows ?? null,
    uniqueLangfuseTraces: status?.unique_langfuse_traces ?? null,
    totalNonSyntheticTraces: status?.total_non_synthetic_traces ?? null,
    totalRealGrievanceTraces:
      status?.total_real_grievance_traces ?? uniqueCounts.REAL_GRIEVANCE ?? null,
    totalSyntheticTraces:
      status?.total_synthetic_traces ?? uniqueCounts.SYNTHETIC_DEMO ?? null,
    totalSlaSchedulerTraces:
      status?.total_sla_scheduler_traces ?? uniqueCounts.SLA_SCHEDULER ?? null,
    executionCounts: {
      REAL_GRIEVANCE: executionCounts.REAL_GRIEVANCE ?? null,
      SYNTHETIC_DEMO: executionCounts.SYNTHETIC_DEMO ?? null,
      SLA_SCHEDULER: executionCounts.SLA_SCHEDULER ?? null,
    },
    latestRealGrievanceId: latestReal?.grievance_id || 'None recorded',
    latestRealTraceId: latestReal?.trace_id || null,
    latestRealExportState: latestReal ? normalizeExportState(latestReal) : 'QUEUED',
    policyDecision: summary.policy_decision || 'Not available',
    departmentRouting: summary.department_routing || 'Not available',
    actionAgentResult: summary.action_agent_result || 'Not available',
    mockWebhookResult: formatMockWebhookResult(summary.mock_webhook_result),
    openAuthorizedTraceUrl: latestReal?.trace_url || null,
    traceExportVerified: Boolean(
      status?.trace_export_verified ||
        (latestReal && normalizeExportState(latestReal) === 'VERIFIED')
    ),
  }
}

export function buildPublicJudgeDemo(status) {
  const pub = status?.public_judge_trace
  if (!pub || pub.synthetic !== true) {
    return null
  }
  const summary = pub.summary || {}
  return {
    label: 'Synthetic Demo',
    grievanceId: pub.grievance_id || 'Not available',
    traceId: pub.trace_id || null,
    workflowResult: pub.workflow_status || 'Not available',
    policyDecision: summary.policy_decision || 'Not available',
    departmentRouting: summary.department_routing || 'Not available',
    actionAgentResult: summary.action_agent_result || 'Not available',
    mockWebhookResult: formatMockWebhookResult(summary.mock_webhook_result),
    publicTraceUrl: pub.trace_url || null,
    exportState: normalizeExportState(pub),
  }
}

export function groupTracesByCategory(traces = [], categorizedTraces = null) {
  if (categorizedTraces) {
    return {
      REAL_GRIEVANCE: categorizedTraces.REAL_GRIEVANCE || [],
      SYNTHETIC_DEMO: categorizedTraces.SYNTHETIC_DEMO || [],
      SLA_SCHEDULER: categorizedTraces.SLA_SCHEDULER || [],
    }
  }
  const grouped = {
    REAL_GRIEVANCE: [],
    SYNTHETIC_DEMO: [],
    SLA_SCHEDULER: [],
  }
  for (const trace of traces) {
    grouped[classifyTraceCategory(trace)].push(trace)
  }
  return grouped
}
