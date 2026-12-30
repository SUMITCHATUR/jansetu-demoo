export const STATUS_ORDER = [
  'Registered',
  'Assigned',
  'In Progress',
  'Under Review',
  'Resolved',
  'Reopened',
]

export function statusSlug(status) {
  return String(status || 'unknown')
    .toLowerCase()
    .replaceAll(' ', '-')
}

export function policyStatusSlug(policyStatus) {
  if (!policyStatus) return 'pending'
  return String(policyStatus).toLowerCase().replaceAll('_', '-')
}

export function formatPolicyStatus(policyStatus) {
  if (!policyStatus) return 'Not Evaluated'
  return String(policyStatus).replaceAll('_', ' ')
}

export function isHumanReviewCase(item) {
  if (!item) return false
  if (item.requires_human_review === true) return true
  if (item.sensitive === true) return true
  if (item.officer_assignment_status === 'HUMAN_REVIEW_PENDING') return true
  if (item.status === 'Under Review') return true
  return [
    'HUMAN_REVIEW_REQUIRED',
    'MASTER_DATA_UNAVAILABLE',
    'CATEGORY_NOT_FOUND',
    'JURISDICTION_UNVERIFIED',
  ].includes(item.policy_status)
}

const POLICY_FLAGGED_STATUSES = [
  'MASTER_DATA_UNAVAILABLE',
  'CATEGORY_NOT_FOUND',
  'JURISDICTION_UNVERIFIED',
  'HUMAN_REVIEW_REQUIRED',
]

export function isPolicyFlaggedCase(item) {
  return POLICY_FLAGGED_STATUSES.includes(item?.policy_status)
}

export function getHumanReviewCounts(items) {
  const reviewItems = items.filter(isHumanReviewCase)
  return {
    sensitive: reviewItems.filter((item) => item.sensitive === true).length,
    policyFlagged: reviewItems.filter(isPolicyFlaggedCase).length,
    underReview: reviewItems.filter((item) => item.status === 'Under Review').length,
  }
}

export function getSlaAlertRows(alerts, isCollector) {
  if (isCollector) {
    return alerts.map((item) => ({
      key: `${item.department || 'Unassigned'}-${item.alert_type}-${item.alert_status}`,
      department: item.department || 'Unassigned',
      alertType: item.alert_type,
      alertStatus: item.alert_status,
      count: item.count,
    }))
  }

  return alerts.map((item) => ({
    key: item.id,
    id: item.id,
    grievanceId: item.grievance_id,
    department: item.department || 'Unassigned',
    alertType: item.alert_type,
    createdAt: item.created_at,
    notificationStatus: item.notification_status,
    acknowledgedAt: item.acknowledged_at,
    acknowledgedBy: item.acknowledged_by,
  }))
}

export function getSlaEscalationRows(escalations, isCollector) {
  if (isCollector) {
    return escalations.map((item) => ({
      key: `${item.department || 'Unassigned'}-${item.escalation_level}-${item.notification_status}`,
      department: item.department || 'Unassigned',
      escalationLevel: item.escalation_level,
      notificationStatus: item.notification_status,
      count: item.count,
    }))
  }

  return escalations.map((item) => ({
    key: item.id,
    grievanceId: item.grievance_id,
    actionResult: item.action_result,
    escalationLevel: item.escalation_level,
    createdAt: item.created_at,
    notificationStatus: item.notification_status,
  }))
}

export function formatAdminDate(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

export function formatEscalationTier(tier) {
  if (!tier || tier === 'NONE') return null
  return String(tier).replaceAll('_', ' ')
}

export function formatSensitiveFlag(sensitive) {
  if (sensitive === true) return { label: 'Sensitive', tone: 'sensitive' }
  if (sensitive === false) return { label: 'Standard', tone: 'standard' }
  return { label: 'Not Evaluated', tone: 'pending' }
}

export function truncateText(text, maxLen = 96) {
  if (!text) return '—'
  if (text.length <= maxLen) return text
  return `${text.slice(0, maxLen).trimEnd()}…`
}

export function resolveIncidentPrimaryId(group, pendingSelection) {
  // assign-primary requires the persisted primary selection; an unsaved
  // dropdown choice must never override it.
  return group?.primary?.primary_grievance_id || pendingSelection || null
}

export function validatePrimaryAssignment({ persistedPrimaryId, reason }) {
  // Returns the user-visible validation message that must be shown near the
  // Review & Assign Primary button, or null when the request may proceed.
  // Only a persisted (saved) primary may be assigned — an unsaved dropdown
  // selection is rejected client-side because the backend requires the
  // saved _primary_selection to match.
  if (!persistedPrimaryId) {
    return 'Select and save a primary complaint before assignment.'
  }
  if (!reason || reason.trim().length < 5) {
    return 'Enter a review reason before executing the assignment.'
  }
  return null
}

export function resolveAdminError(err, fallback = 'Unable to complete request.') {
  if (!err || !err.message) return fallback
  if (err.message === 'NETWORK_ERROR') {
    return 'Cannot reach the FastAPI backend. Please verify the server is running.'
  }
  return err.message
}
