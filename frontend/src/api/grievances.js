import {
  clearStaffSession,
  getAccessToken,
  notifyStaffSessionExpired,
  saveAccessToken,
} from './authSession.js'
import { normalizeCitizenTrackingResponse } from './citizenTracking.js'

const viteEnv = import.meta.env || {}
const configuredBaseUrl = viteEnv.VITE_API_BASE_URL

/**
 * Resolve backend API base URL from VITE_API_BASE_URL, falling back to Vite's /api proxy.
 */
export const API_BASE_URL = (
  configuredBaseUrl !== undefined && configuredBaseUrl.trim() !== ''
    ? configuredBaseUrl.trim()
    : '/api'
).replace(/\/+$/, '')

/**
 * Normalize FastAPI / Pydantic error responses into a readable message.
 */
async function parseErrorMessage(response, fallbackMessage) {
  const payload = await response.json().catch(() => null)
  if (!payload) {
    return fallbackMessage
  }
  if (typeof payload.detail === 'string' && payload.detail.trim()) {
    return payload.detail
  }
  if (Array.isArray(payload.detail) && payload.detail.length > 0) {
    return payload.detail
      .map((item) => item?.msg || item?.message || JSON.stringify(item))
      .join('; ')
  }
  return fallbackMessage
}

export const AI_INTAKE_TIMEOUT_MS = Number(viteEnv.VITE_AI_TIMEOUT_MS) || 75000

function isPublicApiRequest(path, method = 'GET') {
  const normalizedMethod = method.toUpperCase()
  return (
    (normalizedMethod === 'POST' &&
      ['/auth/login', '/ai/intake', '/grievances', '/grievances/confirm'].includes(path)) ||
    (normalizedMethod === 'GET' &&
      (path === '/' || path === '/health' || path.startsWith('/track/'))) ||
    (normalizedMethod === 'POST' && /^\/grievances\/[^/]+\/reopen$/.test(path))
  )
}

export function retryAfterMilliseconds(value, now = Date.now()) {
  const retryAfter = String(value || '').trim()
  if (!retryAfter) return null

  if (/^\d+$/.test(retryAfter)) {
    const seconds = Number(retryAfter)
    return Number.isFinite(seconds) ? seconds * 1000 : null
  }

  const retryAt = Date.parse(retryAfter)
  return Number.isFinite(retryAt) ? Math.max(0, retryAt - now) : null
}

function createRequestError(message, code, status, retryAfterMs) {
  const error = new Error(message)
  error.code = code
  if (status !== undefined) error.status = status
  if (retryAfterMs !== undefined) error.retryAfterMs = retryAfterMs
  return error
}

async function requestJson(
  path,
  options = {},
  { fallbackError = 'Request failed', notFoundError = 'Record not found', timeoutMs = 0 } = {}
) {
  const url = `${API_BASE_URL}${path}`
  const controller = timeoutMs > 0 ? new AbortController() : null
  const timerId =
    controller && timeoutMs > 0
      ? setTimeout(() => controller.abort(), timeoutMs)
      : null

  let response
  try {
    const headers = { ...(options.headers || {}) }
    if (isPublicApiRequest(path, options.method || 'GET')) {
      delete headers.Authorization
    } else {
      const token = getAccessToken()
      if (token) headers.Authorization = `Bearer ${token}`
    }
    if (!(typeof FormData !== 'undefined' && options.body instanceof FormData)) {
      headers['Content-Type'] = headers['Content-Type'] || 'application/json'
    }
    response = await fetch(url, {
      ...options,
      signal: controller ? controller.signal : options.signal,
      headers,
    })
  } catch (err) {
    if (err && err.name === 'AbortError') {
      throw new Error('TIMEOUT_ERROR', { cause: err })
    }
    throw new Error('NETWORK_ERROR', { cause: err })
  } finally {
    if (timerId !== null) {
      clearTimeout(timerId)
    }
  }

  if (!response.ok) {
    if (response.status === 404) {
      throw new Error(notFoundError)
    }
    if (response.status === 401) {
      if (path === '/auth/login') {
        throw createRequestError(
          'Invalid username or password.',
          'AUTH_INVALID_CREDENTIALS',
          401
        )
      }
      if (!isPublicApiRequest(path, options.method || 'GET')) {
        clearStaffSession()
        notifyStaffSessionExpired()
        throw createRequestError(
          'Your staff session has expired. Please sign in again.',
          'AUTH_SESSION_EXPIRED',
          401
        )
      }
    }
    if (response.status === 403) {
      throw createRequestError(
        'Your account does not have permission to perform this action.',
        'AUTH_FORBIDDEN',
        403
      )
    }
    const message = await parseErrorMessage(response, fallbackError)
    const retryAfterMs = response.status === 429
      ? retryAfterMilliseconds(response.headers?.get('Retry-After'))
      : undefined
    throw createRequestError(
      message,
      'API_REQUEST_FAILED',
      response.status,
      retryAfterMs
    )
  }

  return response.json()
}

export async function loginStaff(username, password) {
  clearStaffSession()
  const result = await requestJson(
    '/auth/login',
    {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    },
    { fallbackError: 'Unable to sign in.' }
  )
  saveAccessToken(result.access_token)
  try {
    return await getCurrentStaffUser()
  } catch (error) {
    clearStaffSession()
    throw error
  }
}

export function getCurrentStaffUser() {
  return requestJson(
    '/auth/me',
    { method: 'GET' },
    { fallbackError: 'Unable to verify your staff session.' }
  )
}

export async function getTrackingCredentialReissueAvailability() {
  const response = await fetch(`${API_BASE_URL}/openapi.json`, {
    method: 'GET',
    cache: 'no-store',
  })
  if (!response.ok) {
    throw new Error('Unable to verify Demo capability.')
  }
  const schema = await response.json()
  return Boolean(
    schema?.paths?.[
      '/admin/grievances/{grievance_id}/tracking-credential/reissue'
    ]?.post
  )
}

export function reissueTrackingCredential(grievanceId, reason) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/grievances/${id}/tracking-credential/reissue`,
    {
      method: 'POST',
      body: JSON.stringify({ reason }),
      cache: 'no-store',
    },
    { fallbackError: 'Tracking credential reissue could not be completed.' }
  )
}

/**
 * POST /grievances
 * Payload: { complaint_text, location, suggested_category?, is_sensitive? }
 * Never sends department or SLA values from frontend.
 */
export function createGrievance(
  {
    complaint_text,
    problem = null,
    location,
    landmark = null,
    citizen_category = null,
    suggested_category = null,
    policy_evidence_text = null,
    is_sensitive = false,
    intake_session_id = null,
    reported_severity = null,
    reported_urgency = null,
    reported_affected_population = null,
    answers_json = null,
    photos = [],
    confirmation_token = null,
  },
  messages = {}
) {
  const payload = {
    complaint_text,
    ...(problem ? { problem } : {}),
    location: location || null,
    landmark: landmark || null,
    citizen_category: citizen_category || null,
    suggested_category: suggested_category || null,
    policy_evidence_text: policy_evidence_text || null,
    is_sensitive: Boolean(is_sensitive),
    intake_session_id: intake_session_id || null,
    reported_severity: reported_severity ?? null,
    reported_urgency: reported_urgency ?? null,
    reported_affected_population: reported_affected_population ?? null,
    ...(answers_json && Object.keys(answers_json).length > 0
      ? { answers_json: JSON.stringify(answers_json) }
      : {}),
  }
  let body = JSON.stringify(payload)
  if (photos.length > 0) {
    const formData = new FormData()
    Object.entries(payload).forEach(([key, value]) => {
      formData.append(key, value === null ? '' : String(value))
    })
    photos.forEach((photo) => formData.append('photos', photo, photo.name))
    body = formData
  }

  return requestJson(
    '/grievances',
    {
      method: 'POST',
      body,
      headers: confirmation_token
        ? { 'X-Intake-Confirmation': confirmation_token }
        : {},
    },
    { fallbackError: messages.genericError }
  )
}

export function confirmGrievanceSubmission(submission, draftVersion = null, messages = {}) {
  return requestJson(
    '/grievances/confirm',
    {
      method: 'POST',
      body: JSON.stringify({
        submission,
        draft_version: draftVersion,
      }),
    },
    { fallbackError: messages.genericError }
  )
}

export function getIntakePolicyFields({ categoryId = null, category = null } = {}, messages = {}) {
  const params = new URLSearchParams()
  if (categoryId) params.set('category_id', categoryId)
  if (category) params.set('category', category)
  const query = params.toString()
  return requestJson(
    `/intake/policy-fields${query ? `?${query}` : ''}`,
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

export function getGrievanceIntakeFields(grievanceId, trackingCredential = '', messages = {}) {
  return requestJson(
    `/intake/grievances/${encodeURIComponent(grievanceId)}/fields`,
    {
      method: 'GET',
      headers: trackingCredential
        ? { 'X-Citizen-Tracking-Credential': trackingCredential }
        : {},
    },
    { fallbackError: messages.genericError }
  )
}

export function submitGrievanceAnswers(grievanceId, answers, trackingCredential = '', messages = {}) {
  return requestJson(
    `/intake/grievances/${encodeURIComponent(grievanceId)}/answers`,
    {
      method: 'POST',
      body: JSON.stringify({ answers }),
      headers: trackingCredential
        ? { 'X-Citizen-Tracking-Credential': trackingCredential }
        : {},
    },
    { fallbackError: messages.genericError }
  )
}

export function getGrievanceEvidence(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId)
  return requestJson(
    `/admin/grievances/${id}/evidence`,
    {
      method: 'GET',
      headers: {},
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

/**
 * POST /admin/grievances/{grievance_id}/evidence/verify
 * Extension 04 advisory before/after field verification. Never returns a fraud
 * or genuine determination and never changes grievance status.
 */
export function runEvidenceVerification(
  grievanceId,
  { before_evidence_id = null, after_evidence_id = null } = {},
  messages = {}
) {
  const id = encodeURIComponent(grievanceId)
  return requestJson(
    `/admin/grievances/${id}/evidence/verify`,
    {
      method: 'POST',
      body: JSON.stringify({
        before_evidence_id: before_evidence_id || null,
        after_evidence_id: after_evidence_id || null,
      }),
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

/**
 * GET /admin/grievances/{grievance_id}/evidence/verifications
 * Private verification history, newest first, for authorized staff.
 */
export function getEvidenceVerifications(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId)
  return requestJson(
    `/admin/grievances/${id}/evidence/verifications`,
    { method: 'GET' },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

/**
 * POST /officer/grievances/{grievance_id}/evidence
 * Multipart upload reusing the existing private evidence pipeline.
 */
export function uploadOfficerEvidence(
  grievanceId,
  { photos = [], evidence_role = 'after', officer_note = '' } = {},
  messages = {}
) {
  const id = encodeURIComponent(grievanceId)
  const formData = new FormData()
  formData.append('evidence_role', evidence_role)
  if (officer_note && officer_note.trim()) {
    formData.append('officer_note', officer_note.trim())
  }
  photos.forEach((photo) => formData.append('photos', photo, photo.name))
  return requestJson(
    `/officer/grievances/${id}/evidence`,
    { method: 'POST', body: formData },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

export async function getGrievanceEvidenceImage(
  grievanceId,
  evidenceId,
  messages = {}
) {
  const grievance = encodeURIComponent(grievanceId)
  const evidence = encodeURIComponent(evidenceId)
  let response
  try {
    response = await fetch(
      `${API_BASE_URL}/admin/grievances/${grievance}/evidence/${evidence}`,
      {
        method: 'GET',
        headers: getAuthenticatedHeaders(),
      }
    )
  } catch (err) {
    throw new Error('NETWORK_ERROR', { cause: err })
  }
  if (!response.ok) {
    if (response.status === 404) {
      throw new Error(messages.noRecord || 'Evidence not found')
    }
    if (response.status === 401) {
      clearStaffSession()
      notifyStaffSessionExpired()
      throw createRequestError(
        'Your staff session has expired. Please sign in again.',
        'AUTH_SESSION_EXPIRED',
        401
      )
    }
    if (response.status === 403) {
      throw createRequestError(
        'Your account does not have permission to view this evidence.',
        'AUTH_FORBIDDEN',
        403
      )
    }
    const error = new Error(
      await parseErrorMessage(response, messages.genericError || 'Unable to load photo evidence')
    )
    error.status = response.status
    throw error
  }

  function getAuthenticatedHeaders() {
    const headers = {}
    const token = getAccessToken()
    if (token) headers.Authorization = `Bearer ${token}`
    return headers
  }
  return response.blob()
}

/**
 * GET /grievances/{grievance_id}
 */
export function getGrievance(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/grievances/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET /track/{grievance_id}
 */
export function trackGrievance(grievanceId, trackingCredential = '', messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/track/${id}`,
    {
      method: 'GET',
      headers: trackingCredential
        ? { 'X-Citizen-Tracking-Credential': trackingCredential }
        : {},
    },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.trackingCredentialError || messages.noRecord,
    }
  ).then(normalizeCitizenTrackingResponse)
}

/**
 * Citizen-visible tracking is intentionally limited to the public tracking response.
 */
export function fetchFullGrievanceRecord(
  grievanceId,
  trackingCredential = '',
  messages = {}
) {
  return trackGrievance(grievanceId, trackingCredential, messages)
}

/**
 * POST /grievances/{grievance_id}/reopen
 * Payload: { reason }
 */
export function reopenGrievance(
  grievanceId,
  reason,
  trackingCredential = '',
  messages = {}
) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/grievances/${id}/reopen`,
    {
      method: 'POST',
      body: JSON.stringify({ reason }),
      headers: trackingCredential
        ? { 'X-Citizen-Tracking-Credential': trackingCredential }
        : {},
    },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * Allowed officer status transitions matching FastAPI ALLOWED_TRANSITIONS.
 */
export const ALLOWED_STATUS_TRANSITIONS = {
  Registered: ['Assigned', 'Under Review'],
  Assigned: ['In Progress', 'Under Review'],
  'In Progress': ['Resolved', 'Under Review'],
  'Under Review': ['Assigned', 'In Progress'],
  Reopened: ['Assigned', 'In Progress', 'Under Review'],
  Resolved: [],
}

/**
 * GET /grievances
 */
export function getAllGrievances(messages = {}) {
  return requestJson(
    '/grievances',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * PATCH /officer/grievances/{grievance_id}/status
 * Payload: { new_status, note }; the backend derives the actor from the bearer principal.
 */
export function updateGrievanceStatus(
  grievanceId,
  { new_status, note },
  messages = {}
) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/officer/grievances/${id}/status`,
    {
      method: 'PATCH',
      body: JSON.stringify({
        new_status,
        note: note ? note : null,
      }),
    },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * POST /admin/grievances/{grievance_id}/complete-review
 * Completes the review flag only; grievance status is unchanged.
 */
export function completeHumanReview(grievanceId, note, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/grievances/${id}/complete-review`,
    {
      method: 'POST',
      body: JSON.stringify({ note }),
    },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET /admin/audit-logs/{grievance_id}
 */
export function getAuditLogs(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/audit-logs/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * POST /ai/intake
 * Conversational AI Intake Agent (LangGraph + Gemini 3.8 Flash)
 */
export function sendIntakeMessage(
  { message, conversation_history = [], session_id = null, preferred_language = null },
  messages = {}
) {
  return requestJson(
    '/ai/intake',
    {
      method: 'POST',
      body: JSON.stringify({
        message,
        conversation_history,
        session_id,
        preferred_language,
      }),
    },
    {
      fallbackError: messages.genericError,
      timeoutMs: AI_INTAKE_TIMEOUT_MS,
    }
  )
}

/**
 * GET /policy/master/status
 */
export function getMasterStatus(messages = {}) {
  return requestJson(
    '/policy/master/status',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /policy/decisions/{grievance_id}
 */
export function getPolicyDecision(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/policy/decisions/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET /admin/grievances
 */
export function adminListGrievances(messages = {}) {
  return requestJson(
    '/admin/grievances',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/grievances/{grievance_id}
 */
export function adminGetGrievance(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/grievances/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET /admin/grievances/{grievance_id}/actions
 */
export function getGrievanceActions(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/grievances/${id}/actions`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET /admin/actions/overview
 */
export function getActionsOverview(messages = {}) {
  return requestJson(
    '/admin/actions/overview',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/directory
 */
export function getDepartmentDirectory(messages = {}) {
  return requestJson(
    '/admin/directory',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/case-memory/status
 */
export function getCaseMemoryStatus(messages = {}) {
  return requestJson(
    '/admin/case-memory/status',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/case-memory/overview
 */
export function getCaseMemoryOverview(messages = {}) {
  return requestJson(
    '/admin/case-memory/overview',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/case-memory/{grievance_id}
 */
export function getGrievanceCaseMemory(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/case-memory/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * POST /admin/case-memory/search
 */
export function searchCaseMemory(payload, messages = {}) {
  return requestJson(
    '/admin/case-memory/search',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        query_text: payload.query_text,
        query_language: payload.query_language || null,
        category: payload.category || null,
        location: payload.location || null,
        top_k: payload.top_k || undefined,
        similarity_threshold: payload.similarity_threshold ?? undefined,
        include_sensitive: false,
      }),
    },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/duplicate-detection
 * Returns only persisted live-grievance candidates and confirmed incident groups.
 */
export function getDuplicateDetectionOverview(messages = {}) {
  return requestJson(
    '/admin/duplicate-detection',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET /admin/duplicate-relationships/{grievance_id}
 */
export function getGrievanceDuplicateRelationships(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/duplicate-relationships/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * GET protected /admin/sla/grievances/{grievance_id}
 */
export function getGrievanceSla(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/admin/sla/grievances/${id}`,
    { method: 'GET' },
    {
      fallbackError: messages.genericError,
      notFoundError: messages.noRecord,
    }
  )
}

/**
 * POST /officer/grievances/{grievance_id}/duplicates/check
 */
export function checkDuplicateCandidates(grievanceId, messages = {}) {
  const id = encodeURIComponent(grievanceId.trim())
  return requestJson(
    `/officer/grievances/${id}/duplicates/check`,
    {
      method: 'POST',
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

/**
 * Record an authorized human decision on a duplicate candidate.
 */
function decideDuplicateCandidate(candidateId, decision, payload, messages = {}) {
  return requestJson(
    `/officer/duplicate-candidates/${candidateId}/${decision}`,
    {
      method: 'POST',
      headers: {},
      body: JSON.stringify(payload),
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

export function confirmRelatedIncident(candidateId, payload, messages = {}) {
  return decideDuplicateCandidate(candidateId, 'confirm', payload, messages)
}

export function dismissDuplicateCandidate(candidateId, payload, messages = {}) {
  return decideDuplicateCandidate(candidateId, 'dismiss', payload, messages)
}

export function selectIncidentPrimary(groupId, payload, messages = {}) {
  const id = encodeURIComponent(groupId)
  return requestJson(
    `/admin/incident-groups/${id}/select-primary`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

export function assignIncidentPrimary(groupId, payload, messages = {}) {
  const id = encodeURIComponent(groupId)
  return requestJson(
    `/admin/incident-groups/${id}/assign-primary`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

function buildSlaQuery(filters = {}) {
  const query = new URLSearchParams()
  Object.entries(filters).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') {
      query.set(key, value)
    }
  })
  const encoded = query.toString()
  return encoded ? `?${encoded}` : ''
}

/**
 * GET protected /admin/recurring-hotspots
 */
export function getRecurringHotspots(messages = {}) {
  return requestJson(
    '/admin/recurring-hotspots',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET protected /admin/sla/overview
 */
export function getSlaOverview(filters = {}, messages = {}) {
  return requestJson(
    `/admin/sla/overview${buildSlaQuery(filters)}`,
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET protected /admin/sla/alerts
 */
export function getSlaAlerts(filters = {}, messages = {}) {
  return requestJson(
    `/admin/sla/alerts${buildSlaQuery(filters)}`,
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET protected /admin/sla/escalations
 */
export function getSlaEscalations(filters = {}, messages = {}) {
  return requestJson(
    `/admin/sla/escalations${buildSlaQuery(filters)}`,
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * POST protected /admin/sla/evaluate
 */
export function evaluateSlaNow(messages = {}) {
  return requestJson(
    '/admin/sla/evaluate',
    { method: 'POST' },
    { fallbackError: messages.genericError }
  )
}

/**
 * POST protected /admin/sla/alerts/{alert_id}/acknowledge
 */
export function acknowledgeSlaAlert(alertId, messages = {}) {
  return requestJson(
    `/admin/sla/alerts/${alertId}/acknowledge`,
    {
      method: 'POST',
      body: JSON.stringify({}),
    },
    { fallbackError: messages.genericError, notFoundError: messages.noRecord }
  )
}

/**
 * GET protected /admin/observability/status
 */
export function getObservabilityStatus(messages = {}) {
  return requestJson(
    '/admin/observability/status',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * GET protected /admin/observability/traces
 */
export function getObservabilityTraces(messages = {}) {
  return requestJson(
    '/admin/observability/traces',
    { method: 'GET' },
    { fallbackError: messages.genericError }
  )
}

/**
 * POST protected /admin/observability/demo
 */
export function runObservabilityDemo(messages = {}) {
  return requestJson(
    '/admin/observability/demo',
    {
      method: 'POST',
    },
    { fallbackError: messages.genericError }
  )
}

/**
 * POST protected /admin/observability/verify
 */
export function verifyObservabilityExports(messages = {}) {
  return requestJson(
    '/admin/observability/verify',
    {
      method: 'POST',
    },
    { fallbackError: messages.genericError }
  )
}

// ---------------------------------------------------------------------------
// Extension 03: Task workflow API
// ---------------------------------------------------------------------------

/**
 * GET /admin/grievances/{grievanceId}/tasks
 * List all tasks for a grievance (admin).
 */
export function listGrievanceTasks(grievanceId, messages = {}) {
  return requestJson(
    `/admin/grievances/${grievanceId}/tasks`,
    { method: 'GET' },
    { fallbackError: messages.genericError || 'Failed to load tasks' }
  )
}

/**
 * POST /admin/grievances/{grievanceId}/tasks
 * Decompose a grievance into multiple department tasks (admin, requires explicit config rules).
 */
export function decomposeGrievanceIntoTasks(grievanceId, messages = {}) {
  return requestJson(
    `/admin/grievances/${grievanceId}/tasks`,
    { method: 'POST' },
    { fallbackError: messages.genericError || 'Failed to decompose grievance' }
  )
}

/**
 * GET /admin/tasks/{taskId}
 * Get task details with full hand-off history (admin).
 */
export function getTaskDetails(taskId, messages = {}) {
  return requestJson(
    `/admin/tasks/${taskId}`,
    { method: 'GET' },
    { fallbackError: messages.genericError || 'Failed to load task details' }
  )
}

/**
 * PATCH /admin/tasks/{taskId}/status
 * Update task status (admin).
 */
export function updateTaskStatus(taskId, { new_status, note }, messages = {}) {
  return requestJson(
    `/admin/tasks/${taskId}/status`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ new_status, note }),
    },
    { fallbackError: messages.genericError || 'Failed to update task status' }
  )
}

/**
 * POST /admin/tasks/{taskId}/handoff
 * Hand off a task to another department (admin).
 */
export function handoffTask(taskId, { to_department_id, to_department_name, reason }, messages = {}) {
  return requestJson(
    `/admin/tasks/${taskId}/handoff`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ to_department_id, to_department_name, reason }),
    },
    { fallbackError: messages.genericError || 'Failed to hand off task' }
  )
}

/**
 * GET /officer/tasks/queue
 * Get authorized task queue for the authenticated department officer.
 */
export function getOfficerTaskQueue(messages = {}) {
  return requestJson(
    '/officer/tasks/queue',
    { method: 'GET' },
    { fallbackError: messages.genericError || 'Failed to load task queue' }
  )
}

/**
 * GET /officer/tasks/{taskId}
 * Get task details for authorized officer.
 */
export function getOfficerTask(taskId, messages = {}) {
  return requestJson(
    `/officer/tasks/${taskId}`,
    { method: 'GET' },
    { fallbackError: messages.genericError || 'Failed to load task' }
  )
}

/**
 * PATCH /officer/tasks/{taskId}/status
 * Update task status (officer).
 */
export function updateOfficerTaskStatus(taskId, { new_status, note }, messages = {}) {
  return requestJson(
    `/officer/tasks/${taskId}/status`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ new_status, note }),
    },
    { fallbackError: messages.genericError || 'Failed to update task status' }
  )
}

/**
 * POST /officer/tasks/{taskId}/handoff
 * Hand off a task to another department (officer).
 */
export function handoffOfficerTask(taskId, { to_department_id, to_department_name, reason }, messages = {}) {
  return requestJson(
    `/officer/tasks/${taskId}/handoff`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ to_department_id, to_department_name, reason }),
    },
    { fallbackError: messages.genericError || 'Failed to hand off task' }
  )
}
