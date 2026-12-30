import assert from 'node:assert/strict'
import test from 'node:test'
import {
  buildJudgeSummary,
  buildPublicJudgeDemo,
  classifyTraceCategory,
  formatMockWebhookResult,
  groupTracesByCategory,
  normalizeExportState,
} from './observabilitySummary.js'

test('normalizes backend export states to QUEUED, FLUSHED, VERIFIED, or FAILED', () => {
  assert.equal(normalizeExportState('QUEUED'), 'QUEUED')
  assert.equal(normalizeExportState('FLUSH_ATTEMPTED'), 'FLUSHED')
  assert.equal(normalizeExportState('REMOTE_VERIFIED'), 'VERIFIED')
  assert.equal(normalizeExportState('FAILED'), 'FAILED')
  assert.equal(normalizeExportState({ export_status: 'FLUSH_ATTEMPTED' }), 'FLUSHED')
  assert.equal(
    normalizeExportState({ export_status: 'FLUSH_ATTEMPTED', export_state: 'VERIFIED' }),
    'VERIFIED'
  )
})

test('classifies and groups real, synthetic, and SLA scheduler traces distinctly', () => {
  const realTrace = {
    workflow_execution_id: 'real-1',
    workflow_type: 'grievance',
    grievance_id: 'GRV-BD44991A',
    synthetic: false,
  }
  const syntheticTrace = {
    workflow_execution_id: 'syn-1',
    workflow_type: 'synthetic_demo',
    grievance_id: 'DEMO-GRV-1234',
    synthetic: true,
  }
  const slaTrace = {
    workflow_execution_id: 'sla-1',
    workflow_type: 'sla_scheduler',
    grievance_id: null,
    synthetic: false,
  }

  assert.equal(classifyTraceCategory(realTrace), 'REAL_GRIEVANCE')
  assert.equal(classifyTraceCategory(syntheticTrace), 'SYNTHETIC_DEMO')
  assert.equal(classifyTraceCategory(slaTrace), 'SLA_SCHEDULER')

  const grouped = groupTracesByCategory([realTrace, syntheticTrace, slaTrace])
  assert.equal(grouped.REAL_GRIEVANCE.length, 1)
  assert.equal(grouped.SYNTHETIC_DEMO.length, 1)
  assert.equal(grouped.SLA_SCHEDULER.length, 1)
})

test('builds judge summary with all 9 required top-level items from latest real grievance trace', () => {
  const status = {
    status: 'CONNECTED',
    environment: 'hackfusion-demo',
    model_name: 'gemini-3.5-flash-lite',
    total_traced_workflows: 188,
    unique_langfuse_traces: 140,
    total_non_synthetic_traces: 128,
    workflow_execution_counts: {
      REAL_GRIEVANCE: 96,
      SYNTHETIC_DEMO: 12,
      SLA_SCHEDULER: 80,
    },
    unique_trace_counts: {
      REAL_GRIEVANCE: 48,
      SYNTHETIC_DEMO: 12,
      SLA_SCHEDULER: 80,
    },
    trace_export_verified: true,
    latest_real_grievance_trace: {
      workflow_execution_id: 'exec-1',
      grievance_id: 'GRV-BD44991A',
      trace_id: 'c55c532805d92485e458a6643ca85eec',
      trace_url: 'https://jp.cloud.langfuse.com/project/demo/traces/c55c532805d92485e458a6643ca85eec',
      export_status: 'REMOTE_VERIFIED',
      export_state: 'VERIFIED',
      summary: {
        policy_decision: 'APPROVED',
        department_routing: 'Electricity Distribution Department',
        action_agent_result: 'SUCCESS',
        mock_webhook_result: {
          status: 'ACCEPTED',
          receipt_id: 'MOCK-RCPT-GRV-BD44991A-DAD62B64',
        },
      },
    },
  }

  const summary = buildJudgeSummary(status, [])
  assert.equal(summary.langfuseConnection, 'CONNECTED')
  assert.equal(summary.traceEnvironment, 'hackfusion-demo')
  assert.equal(summary.aiModel, 'gemini-3.5-flash-lite')
  assert.equal(summary.totalTracedWorkflows, 188)
  assert.equal(summary.uniqueLangfuseTraces, 140)
  assert.equal(summary.totalNonSyntheticTraces, 128)
  assert.equal(summary.totalRealGrievanceTraces, 48)
  assert.equal(summary.totalSyntheticTraces, 12)
  assert.equal(summary.totalSlaSchedulerTraces, 80)
  assert.deepEqual(summary.executionCounts, {
    REAL_GRIEVANCE: 96,
    SYNTHETIC_DEMO: 12,
    SLA_SCHEDULER: 80,
  })
  assert.equal(summary.latestRealGrievanceId, 'GRV-BD44991A')
  assert.equal(summary.latestRealExportState, 'VERIFIED')
  assert.equal(summary.policyDecision, 'APPROVED')
  assert.equal(summary.departmentRouting, 'Electricity Distribution Department')
  assert.equal(summary.actionAgentResult, 'SUCCESS')
  assert.equal(summary.mockWebhookResult, 'ACCEPTED (MOCK-RCPT-GRV-BD44991A-DAD62B64)')
  assert.equal(
    summary.openAuthorizedTraceUrl,
    'https://jp.cloud.langfuse.com/project/demo/traces/c55c532805d92485e458a6643ca85eec'
  )
  assert.equal(formatMockWebhookResult(null), 'Not executed')
})

test('builds public judge demonstration card only for verified synthetic traces', () => {
  assert.equal(
    buildPublicJudgeDemo({
      public_judge_trace: {
        synthetic: false,
        grievance_id: 'GRV-REAL-1',
        trace_url: 'https://langfuse.example/private',
      },
    }),
    null
  )

  const demo = buildPublicJudgeDemo({
    public_judge_trace: {
      synthetic: true,
      grievance_id: 'DEMO-GRV-8C2D893D',
      trace_id: '8709707d5abc151cc146b8aabd34fcfa',
      workflow_status: 'SUCCESS',
      export_state: 'VERIFIED',
      trace_url: 'https://jp.cloud.langfuse.com/project/cmxm5e5a8004rad0drm0lw1w7/traces/8709707d5abc151cc146b8aabd34fcfa',
      summary: {
        policy_decision: 'APPROVED',
        department_routing: 'Public Works Department',
        action_agent_result: 'SUCCESS',
        mock_webhook_result: {
          status: 'ACCEPTED',
          receipt_id: 'MOCK-RCPT-DEMO-GRV-8C2D893D-8DFB2A7D',
        },
      },
    },
  })

  assert.equal(demo.label, 'Synthetic Demo')
  assert.equal(demo.workflowResult, 'SUCCESS')
  assert.equal(demo.policyDecision, 'APPROVED')
  assert.equal(demo.departmentRouting, 'Public Works Department')
  assert.equal(demo.actionAgentResult, 'SUCCESS')
  assert.equal(demo.mockWebhookResult, 'ACCEPTED (MOCK-RCPT-DEMO-GRV-8C2D893D-8DFB2A7D)')
  assert.equal(demo.exportState, 'VERIFIED')
  assert.equal(
    demo.publicTraceUrl,
    'https://jp.cloud.langfuse.com/project/cmxm5e5a8004rad0drm0lw1w7/traces/8709707d5abc151cc146b8aabd34fcfa'
  )
})
