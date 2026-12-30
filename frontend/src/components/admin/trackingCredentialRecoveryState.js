export const initialCredentialRecoveryState = Object.freeze({
  attempted: false,
  confirming: false,
  loading: false,
  credential: '',
  credentialVisible: false,
  error: '',
  copied: false,
})

export const CREDENTIAL_RECOVERY_OUTCOME_ERROR =
  'The outcome could not be confirmed. Do not retry; verify the audit record first.'

export function getCredentialRecoveryAvailabilityMessage(availability) {
  switch (availability) {
    case 'checking':
      return 'Verifying the Admin session and local Demo recovery capability.'
    case 'identity-mismatch':
      return 'The active staff session did not match this Admin dashboard. Recovery remains disabled.'
    case 'backend-unavailable':
      return 'The backend did not advertise the guarded Demo recovery endpoint. Recovery remains disabled.'
    case 'verification-failed':
      return 'The Admin session or Demo capability could not be verified. Recovery remains disabled.'
    default:
      return ''
  }
}

export function canShowCredentialRecovery({
  dashboardUser,
  verifiedUser,
  backendDemoCapability,
}) {
  return Boolean(
    dashboardUser?.role === 'ADMIN' &&
      verifiedUser?.role === 'ADMIN' &&
      dashboardUser.user_id === verifiedUser.user_id &&
      dashboardUser.username === verifiedUser.username &&
      backendDemoCapability === true
  )
}

export function credentialRecoveryReducer(state, action) {
  switch (action.type) {
    case 'confirm':
      return state.attempted
        ? state
        : { ...state, confirming: true, error: '' }
    case 'cancel-confirm':
      return state.attempted
        ? state
        : { ...state, confirming: false }
    case 'request-started':
      return state.attempted
        ? state
        : {
            ...state,
            attempted: true,
            confirming: false,
            loading: true,
            error: '',
          }
    case 'request-succeeded':
      return {
        ...state,
        loading: false,
        credential: action.credential,
        credentialVisible: true,
      }
    case 'request-failed':
      return {
        ...state,
        loading: false,
        error: CREDENTIAL_RECOVERY_OUTCOME_ERROR,
      }
    case 'credential-closed':
      return {
        ...state,
        credential: '',
        credentialVisible: false,
        copied: false,
      }
    case 'copied':
      return { ...state, copied: true }
    case 'copy-failed':
      return { ...state, copied: false }
    case 'clear':
      return initialCredentialRecoveryState
    default:
      return state
  }
}
