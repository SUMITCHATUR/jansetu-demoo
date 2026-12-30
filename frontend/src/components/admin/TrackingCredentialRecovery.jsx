import { useEffect, useReducer, useRef, useState } from 'react'
import { reissueTrackingCredential } from '../../api/grievances'
import {
  credentialRecoveryReducer,
  initialCredentialRecoveryState,
} from './trackingCredentialRecoveryState'

export function TrackingCredentialRecovery({ onClose, onAttempt }) {
  const [state, dispatch] = useReducer(
    credentialRecoveryReducer,
    initialCredentialRecoveryState
  )
  const [grievanceId, setGrievanceId] = useState('')
  const [reason, setReason] = useState('')
  const requestStarted = useRef(false)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    function clearOnPageHide() {
      dispatch({ type: 'clear' })
    }

    window.addEventListener('pagehide', clearOnPageHide)
    return () => {
      mounted.current = false
      window.removeEventListener('pagehide', clearOnPageHide)
      dispatch({ type: 'clear' })
    }
  }, [])

  function closeDialog() {
    if (state.loading) return
    dispatch({ type: 'clear' })
    onClose()
  }

  async function confirmReissue() {
    if (requestStarted.current || state.attempted) return
    requestStarted.current = true
    onAttempt()
    dispatch({ type: 'request-started' })
    try {
      const result = await reissueTrackingCredential(grievanceId.trim(), reason.trim())
      if (
        typeof result?.tracking_credential !== 'string' ||
        result.tracking_credential.length === 0 ||
        result.grievance_id !== grievanceId.trim()
      ) {
        throw new Error('Unverifiable reissue response.')
      }
      if (mounted.current) {
        dispatch({
          type: 'request-succeeded',
          credential: result.tracking_credential,
        })
      }
    } catch {
      if (mounted.current) dispatch({ type: 'request-failed' })
    }
  }

  async function copyCredential() {
    if (!state.credential) return
    try {
      await navigator.clipboard.writeText(state.credential)
      dispatch({ type: 'copied' })
    } catch {
      dispatch({ type: 'copy-failed' })
    }
  }

  const validForm =
    grievanceId.trim().length > 0 &&
    grievanceId.trim().length <= 30 &&
    reason.trim().length >= 5 &&
    reason.trim().length <= 1000

  return (
    <div
      className="tracking-recovery-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="tracking-recovery-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) closeDialog()
      }}
    >
      <section className="tracking-recovery-dialog">
        <header className="tracking-recovery-header">
          <div>
            <span className="admin-modal-kicker">LOCAL DEMO · ADMIN ONLY</span>
            <h2 id="tracking-recovery-title">Tracking credential recovery</h2>
          </div>
          <button
            type="button"
            className="admin-modal-close"
            onClick={closeDialog}
            disabled={state.loading}
            aria-label="Close credential recovery"
          >
            ✕
          </button>
        </header>

        <div className="tracking-recovery-content">
          <p>
            Reissuing immediately invalidates the previous credential. Grievance status and
            complaint data are not changed.
          </p>

          {!state.attempted && !state.confirming && (
            <form
              className="tracking-recovery-form"
              onSubmit={(event) => {
                event.preventDefault()
                if (validForm) dispatch({ type: 'confirm' })
              }}
            >
              <label htmlFor="tracking-recovery-grievance-id">Grievance ID</label>
              <input
                id="tracking-recovery-grievance-id"
                value={grievanceId}
                onChange={(event) => setGrievanceId(event.target.value)}
                maxLength={30}
                required
                autoComplete="off"
              />

              <label htmlFor="tracking-recovery-reason">Mandatory reason</label>
              <textarea
                id="tracking-recovery-reason"
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                minLength={5}
                maxLength={1000}
                rows={3}
                required
              />

              <button
                type="submit"
                className="admin-btn-primary"
                disabled={!validForm}
              >
                Review reissue
              </button>
            </form>
          )}

          {state.confirming && (
            <div className="tracking-recovery-confirm" role="alertdialog">
              <strong>Confirm one-time credential reissue?</strong>
              <p>
                This replaces the existing credential for {grievanceId.trim()}. The
                previous credential will stop working. This request is sent only once.
              </p>
              <div className="tracking-recovery-actions">
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={() => dispatch({ type: 'cancel-confirm' })}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="admin-btn-primary"
                  onClick={confirmReissue}
                >
                  Confirm reissue
                </button>
              </div>
            </div>
          )}

          {state.loading && (
            <p className="tracking-recovery-status" role="status">
              Reissue request sent. Do not retry while the result is pending.
            </p>
          )}

          {state.error && (
            <p className="admin-alert admin-alert-error" role="alert">
              {state.error}
            </p>
          )}

          {state.attempted && !state.loading && !state.credentialVisible && !state.error && (
            <p className="tracking-recovery-status" role="status">
              The credential was shown once and cannot be retrieved again.
            </p>
          )}
        </div>

        {state.credentialVisible && (
          <div
            className="tracking-recovery-secret-backdrop"
            role="dialog"
            aria-modal="true"
            aria-labelledby="tracking-recovery-secret-title"
          >
            <section className="tracking-recovery-secret">
              <h3 id="tracking-recovery-secret-title">Copy the new credential now</h3>
              <p>
                This plaintext is displayed once. Closing this window clears it from the
                page; it will not be saved or shown again.
              </p>
              <input
                className="tracking-recovery-secret-value"
                type="text"
                aria-label="One-time tracking credential"
                value={state.credential}
                readOnly
                autoComplete="off"
                spellCheck={false}
                onFocus={(event) => event.currentTarget.select()}
              />
              <div className="tracking-recovery-actions">
                <button
                  type="button"
                  className="admin-btn-secondary"
                  onClick={copyCredential}
                >
                  {state.copied ? 'Copied' : 'Copy credential'}
                </button>
                <button
                  type="button"
                  className="admin-btn-primary"
                  onClick={() => dispatch({ type: 'credential-closed' })}
                >
                  Close and clear
                </button>
              </div>
            </section>
          </div>
        )}
      </section>
    </div>
  )
}
