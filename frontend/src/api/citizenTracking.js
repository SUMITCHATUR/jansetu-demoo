const TRACKING_CREDENTIAL_PREFIX = 'jansetu_tracking_credential:'

export function normalizeCitizenTrackingResponse(response) {
  if (
    !response ||
    typeof response.grievance_id !== 'string' ||
    typeof response.current_status !== 'string' ||
    typeof response.created_at !== 'string' ||
    !Array.isArray(response.timeline)
  ) {
    throw new TypeError('Invalid citizen tracking response.')
  }

  const timeline = response.timeline.map((item) => {
    if (
      !item ||
      (item.old_status !== null && typeof item.old_status !== 'string') ||
      typeof item.new_status !== 'string' ||
      typeof item.changed_at !== 'string'
    ) {
      throw new TypeError('Invalid citizen tracking timeline.')
    }

    return {
      old_status: item.old_status,
      new_status: item.new_status,
      changed_at: item.changed_at,
    }
  })

  return {
    grievance_id: response.grievance_id,
    current_status: response.current_status,
    created_at: response.created_at,
    timeline,
  }
}

export function saveTrackingCredential(grievanceId, credential) {
  if (!grievanceId || !credential) return false
  try {
    window.sessionStorage.setItem(
      `${TRACKING_CREDENTIAL_PREFIX}${grievanceId}`,
      credential
    )
    return true
  } catch {
    return false
  }
}

export function getTrackingCredential(grievanceId) {
  if (!grievanceId) return ''
  try {
    return window.sessionStorage.getItem(
      `${TRACKING_CREDENTIAL_PREFIX}${grievanceId}`
    ) || ''
  } catch {
    return ''
  }
}
