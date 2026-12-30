import { useCallback, useEffect, useState } from 'react'
import {
  getEvidenceVerifications,
  runEvidenceVerification,
} from '../../api/grievances'
import { formatAdminDate, resolveAdminError } from './adminUtils'

const OUTCOME_LABELS = {
  PLAUSIBLE: 'Plausible (advisory)',
  SUSPICIOUS: 'Suspicious - human review required',
  UNCERTAIN: 'Uncertain - human review required',
  NEEDS_MORE_EVIDENCE: 'Needs more evidence',
}

const REASON_LABELS = {
  BEFORE_EVIDENCE_MISSING: 'A before-repair photo is required.',
  AFTER_EVIDENCE_MISSING: 'An after-repair photo is required.',
  BEFORE_IMAGE_UNCLEAR: 'The before photo is too small, unreadable, or unclear.',
  AFTER_IMAGE_UNCLEAR: 'The after photo is too small, unreadable, or unclear.',
  BEFORE_TIMESTAMP_MISSING: 'The before photo has no usable capture timestamp.',
  AFTER_TIMESTAMP_MISSING: 'The after photo has no usable capture timestamp.',
  BEFORE_LOCATION_MISSING: 'The before photo has no usable capture location metadata.',
  AFTER_LOCATION_MISSING: 'The after photo has no usable capture location metadata.',
  REUSED_EVIDENCE_FROM_OTHER_RECORD:
    'This image matches another stored evidence record; staff must review.',
  REUSED_OR_COPIED_IMAGE:
    'The before and after photos appear reused or copied; staff must review.',
  CROPPED_OR_MODIFIED_IMAGE_SUSPECTED:
    'The photos look similar enough to need human review for cropping or edits.',
  TIMESTAMP_ORDER_INVALID:
    'The after-photo timestamp is earlier than the before-photo timestamp.',
  LOCATION_MISMATCH:
    'The capture locations of the before and after photos differ.',
}

const SIGNALS = [
  {
    key: 'image_similarity',
    label: 'Image comparison',
    values: {
      DISTINCT: 'Distinct images',
      REUSED_OR_COPIED: 'Reused or copied image',
      CROPPED_OR_MODIFIED_SUSPECTED: 'Possible crop or modification',
      UNAVAILABLE: 'Image unavailable',
    },
  },
  {
    key: 'timestamp_order',
    label: 'Capture timestamps',
    values: {
      VALID: 'After photo is not earlier than before photo',
      INVALID: 'After photo timestamp precedes before photo',
      MISSING: 'Missing timestamp metadata',
      NOT_COMPARABLE: 'Not enough timestamps to compare',
    },
  },
  {
    key: 'location_match',
    label: 'Capture locations',
    values: {
      MATCH: 'Locations align within tolerance',
      MISMATCH: 'Locations differ beyond tolerance',
      MISSING: 'Missing location metadata',
      NOT_COMPARABLE: 'Not enough location metadata to compare',
    },
  },
]

function formatReason(code) {
  return REASON_LABELS[code] || String(code || '').replaceAll('_', ' ')
}

export function EvidenceVerificationPanel({
  grievanceId,
  onVerificationComplete,
}) {
  const [history, setHistory] = useState([])
  const [loading, setLoading] = useState(true)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')

  const loadHistory = useCallback(async () => {
    if (!grievanceId) return
    setError('')
    try {
      const data = await getEvidenceVerifications(grievanceId)
      setHistory(Array.isArray(data) ? data : [])
    } catch (err) {
      setError(
        resolveAdminError(err, 'Unable to load evidence verification history.')
      )
    } finally {
      setLoading(false)
    }
  }, [grievanceId])

  useEffect(() => {
    let cancelled = false
    setHistory([])
    setLoading(true)
    getEvidenceVerifications(grievanceId)
      .then((data) => {
        if (!cancelled) setHistory(Array.isArray(data) ? data : [])
      })
      .catch((err) => {
        if (!cancelled) {
          setError(
            resolveAdminError(err, 'Unable to load evidence verification history.')
          )
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [grievanceId])

  async function handleRunVerification() {
    if (!grievanceId || running) return
    setRunning(true)
    setError('')
    try {
      const result = await runEvidenceVerification(grievanceId)
      setHistory((previous) => [
        result,
        ...previous.filter(
          (item) => item.verification_id !== result.verification_id
        ),
      ])
      if (onVerificationComplete) onVerificationComplete(result)
    } catch (err) {
      setError(
        resolveAdminError(err, 'Unable to run evidence field verification.')
      )
    } finally {
      setRunning(false)
    }
  }

  const latest = history[0] || null

  return (
    <div className="evidence-verification-panel">
      <div className="evidence-verification-head">
        <div>
          <h4>Field Verification (E04)</h4>
          <p>
            Compares the latest before/after photos. Advisory only: this never
            declares a repair genuine or fraudulent and never changes grievance
            status.
          </p>
        </div>
        <div className="evidence-verification-actions">
          <button
            type="button"
            className="admin-btn-primary"
            onClick={handleRunVerification}
            disabled={running}
          >
            {running ? 'Verifying...' : 'Run field verification'}
          </button>
          <button
            type="button"
            className="admin-btn-secondary"
            onClick={loadHistory}
            disabled={loading || running}
          >
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="admin-alert admin-alert-error" role="alert">
          {error}
        </div>
      )}

      {loading ? (
        <p className="admin-muted-empty">Loading verification history...</p>
      ) : !latest ? (
        <p className="admin-muted-empty">
          No field verification has been run for this grievance yet.
        </p>
      ) : (
        <div className="evidence-verification-result">
          <div className="evidence-verification-badges">
            <span
              className={`admin-badge evidence-outcome evidence-outcome-${latest.outcome.toLowerCase()}`}
            >
              {OUTCOME_LABELS[latest.outcome] || latest.outcome}
            </span>
            <span
              className={`admin-badge ${
                latest.human_review_required
                  ? 'badge-under-review'
                  : 'badge-standard'
              }`}
            >
              {latest.human_review_required
                ? 'Human review required'
                : 'No human-review escalation from this assessment'}
            </span>
          </div>

          <p className="evidence-verification-message">{latest.message}</p>

          {latest.reasons?.length > 0 && (
            <div className="evidence-verification-reasons">
              <strong>Reason codes</strong>
              <ul>
                {latest.reasons.map((code) => (
                  <li key={code}>{formatReason(code)}</li>
                ))}
              </ul>
            </div>
          )}

          {latest.signals && (
            <dl className="evidence-verification-signals">
              {SIGNALS.map(({ key, label, values }) => {
                const rawValue = latest.signals[key]
                if (!rawValue) return null
                return (
                  <div key={key}>
                    <dt>{label}</dt>
                    <dd>{values[rawValue] || String(rawValue)}</dd>
                  </div>
                )
              })}
            </dl>
          )}

          {latest.human_review_required && (
            <div className="admin-info-banner" role="status">
              <strong>Human authority remains final.</strong>
              <p>
                This assessment does not establish fraud. An authorized admin
                must complete the existing human-review workflow before
                resolution is permitted.
              </p>
            </div>
          )}

          <small className="evidence-verification-meta">
            Assessment #{latest.verification_id} recorded{' '}
            {formatAdminDate(latest.created_at)} by {latest.evaluated_by}
            {history.length > 1 ? ` - ${history.length} total assessments` : ''}
          </small>
        </div>
      )}
    </div>
  )
}
