import { useEffect, useState } from 'react'
import {
  getGrievanceIntakeFields,
  submitGrievanceAnswers,
} from '../api/grievances'
import { DynamicIntakeFields } from './DynamicIntakeFields'
import { validateDynamicAnswersLocally } from './dynamicAnswers'

/**
 * Lets a citizen supply missing dynamic intake answers for an existing
 * grievance. Answers are appended to the same grievance ID — never a new
 * complaint — and the backend appends an audit record.
 */
export function SupplementaryAnswers({ t, grievanceId, trackingCredential }) {
  const [schema, setSchema] = useState(null)
  const [answers, setAnswers] = useState({})
  const [errors, setErrors] = useState([])
  const [loading, setLoading] = useState(() =>
    Boolean(grievanceId && trackingCredential)
  )
  const [submitting, setSubmitting] = useState(false)
  const [notice, setNotice] = useState('')
  const [missingCount, setMissingCount] = useState(0)
  const [error, setError] = useState('')

  const [prevTrackingKey, setPrevTrackingKey] = useState(
    `${grievanceId ?? ''}|${trackingCredential ? 'set' : ''}`
  )
  const trackingKey = `${grievanceId ?? ''}|${trackingCredential ? 'set' : ''}`
  if (prevTrackingKey !== trackingKey) {
    setPrevTrackingKey(trackingKey)
    setSchema(null)
    setAnswers({})
    setErrors([])
    setNotice('')
    setMissingCount(0)
    setError('')
    setLoading(Boolean(grievanceId && trackingCredential))
  }

  useEffect(() => {
    if (!grievanceId || !trackingCredential) return undefined
    let cancelled = false
    getGrievanceIntakeFields(grievanceId, trackingCredential, t)
      .then((result) => {
        if (cancelled) return
        setSchema(result)
        setMissingCount((result.missing_fields || []).length)
      })
      .catch(() => {
        if (!cancelled) setSchema({ active_policy: false, fields: [] })
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [grievanceId, trackingCredential, t])

  if (!schema || !schema.active_policy || (schema.fields || []).length === 0) {
    return null
  }

  function handleChange(fieldId, value) {
    setAnswers((current) => ({ ...current, [fieldId]: value }))
    setErrors((current) => current.filter((item) => item.field !== fieldId))
  }

  async function handleSubmit(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    const localErrors = validateDynamicAnswersLocally(schema, answers)
    if (localErrors.length > 0) {
      setErrors(localErrors)
      setError(t.dynamicAnswersIncomplete)
      return
    }
    setSubmitting(true)
    try {
      const result = await submitGrievanceAnswers(
        grievanceId,
        answers,
        trackingCredential,
        t
      )
      setAnswers({})
      setErrors([])
      const remaining = result.missing_fields || []
      setMissingCount(remaining.length)
      setNotice(
        remaining.length > 0
          ? t.dynamicAnswersPartial.replace('{count}', String(remaining.length))
          : t.dynamicAnswersSaved
      )
      setSchema((current) =>
        current ? { ...current, missing_fields: remaining } : current
      )
    } catch (err) {
      setError(err?.message || t.genericError)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section className="supplementary-answers" aria-label={t.dynamicSupplementaryTitle}>
      <h4>{t.dynamicSupplementaryTitle}</h4>
      <p className="field-hint">{t.dynamicSupplementaryHint}</p>
      {!loading && missingCount > 0 && (
        <p className="field-hint" role="status">
          {t.dynamicMissingCount.replace('{count}', String(missingCount))}
        </p>
      )}
      {loading && <p className="field-hint">{t.dynamicFieldsLoading}</p>}
      <form onSubmit={handleSubmit}>
        <DynamicIntakeFields
          t={t}
          schema={schema}
          values={answers}
          errors={errors}
          onChange={handleChange}
          disabled={submitting}
          idPrefix={`supp-${grievanceId}`}
        />
        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="alert alert-success" role="status">
            {notice}
          </div>
        )}
        <button className="secondary-button" type="submit" disabled={submitting || loading}>
          {submitting ? t.dynamicAnswersSubmitting : t.dynamicAnswersSubmit}
        </button>
      </form>
    </section>
  )
}
