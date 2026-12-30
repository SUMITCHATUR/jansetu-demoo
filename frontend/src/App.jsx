import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import {
  confirmGrievanceSubmission,
  createGrievance,
  fetchFullGrievanceRecord,
  getCurrentStaffUser,
  getIntakePolicyFields,
  reopenGrievance,
} from './api/grievances'
import {
  clearStaffSession,
  getAccessToken,
  getStaffSessionExpiredEventName,
} from './api/authSession'
import {
  getTrackingCredential,
  saveTrackingCredential,
} from './api/citizenTracking'
import { isStaffRole } from './auth/roles'
import { BridgeMark } from './components/BridgeMark'
import { ChatIntakePanel } from './components/ChatIntakePanel'
import { DynamicIntakeFields } from './components/DynamicIntakeFields'
import { validateDynamicAnswersLocally } from './components/dynamicAnswers'
import { EvidenceUploadField } from './components/EvidenceUploadField'
import { PriorityImpactFields } from './components/PriorityImpactFields'
import { TrackingPanel } from './components/TrackingPanel'
import {
  canAutomaticallyRetrySubmission,
  citizenIntakeStore,
  submissionFailureState,
  submissionRetryAt,
} from './citizenIntakeStore'
import { StaffLogin } from './components/StaffLogin'
import { AdminDashboard } from './components/admin/AdminDashboard'
import { translations } from './i18n/translations'

const RECENT_IDS_KEY = 'dragon_breath_recent_grievance_ids'

function newIntakeSessionId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  return `INTAKE-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function loadRecentIds() {
  try {
    const raw = window.localStorage.getItem(RECENT_IDS_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed) ? parsed.filter((item) => typeof item === 'string') : []
  } catch {
    return []
  }
}

function saveRecentId(id) {
  if (!id) return []
  const existing = loadRecentIds().filter((item) => item !== id)
  const next = [id, ...existing].slice(0, 5)
  try {
    window.localStorage.setItem(RECENT_IDS_KEY, JSON.stringify(next))
  } catch {
    // Ignore storage quota or private-mode errors
  }
  return next
}

function resolveErrorMessage(err, t) {
  if (!err || !err.message) return t.genericError
  if (err.message === 'NETWORK_ERROR') return t.networkError
  return err.message
}

function CitizenPortal({ onOpenAdmin }) {
  const [language, setLanguage] = useState('en')
  const [activeTab, setActiveTab] = useState('submit')
  const [showManualForm, setShowManualForm] = useState(false)

  // Complaint submission state
  const [complaint, setComplaint] = useState('')
  const [location, setLocation] = useState('')
  const [landmark, setLandmark] = useState('')
  const [citizenCategory, setCitizenCategory] = useState('')
  const [priorityFacts, setPriorityFacts] = useState({
    reported_severity: null,
    reported_urgency: null,
    reported_affected_population: null,
  })
  const [evidenceFiles, setEvidenceFiles] = useState([])
  const [submitting, setSubmitting] = useState(false)
  const [created, setCreated] = useState(null)
  const [copiedId, setCopiedId] = useState(false)
  const [copiedCredential, setCopiedCredential] = useState(false)
  const [trackingCredential, setTrackingCredential] = useState('')
  const [trackingCredentialStored, setTrackingCredentialStored] = useState(true)
  const [submitError, setSubmitError] = useState('')
  const [submitNotice, setSubmitNotice] = useState('')
  const [manualFieldSchema, setManualFieldSchema] = useState(null)
  const [manualAnswers, setManualAnswers] = useState({})
  const [manualFieldErrors, setManualFieldErrors] = useState([])
  const [draftReady, setDraftReady] = useState(false)
  const [storageError, setStorageError] = useState('')
  const [pendingSubmissions, setPendingSubmissions] = useState([])
  const [retryClock, setRetryClock] = useState(0)
  const [reconfirmationSubmissionId, setReconfirmationSubmissionId] = useState(null)
  const retryingSubmissionIds = useRef(new Set())
  const automaticRetryAttemptedIds = useRef(new Set())

  // Tracking & reopen state
  const [grievanceId, setGrievanceId] = useState('')
  const [tracking, setTracking] = useState(null)
  const [trackingLoading, setTrackingLoading] = useState(false)
  const [trackError, setTrackError] = useState('')
  const [recentIds, setRecentIds] = useState(loadRecentIds)

  const [reopenReason, setReopenReason] = useState('')
  const [reopenLoading, setReopenLoading] = useState(false)
  const [reopenError, setReopenError] = useState('')
  const [reopenSuccess, setReopenSuccess] = useState('')

  const t = useMemo(() => translations[language] || translations.en, [language])

  useEffect(() => {
    let active = true
    Promise.all([
      citizenIntakeStore.loadDraft('manual'),
      citizenIntakeStore.loadSubmissions(),
    ])
      .then(([draft, submissions]) => {
        if (!active) return
        if (draft) {
          setComplaint(draft.complaint || '')
          setLocation(draft.location || '')
          setLandmark(draft.landmark || '')
          setCitizenCategory(draft.citizenCategory || '')
          setPriorityFacts(draft.priorityFacts || {
            reported_severity: null,
            reported_urgency: null,
            reported_affected_population: null,
          })
          setManualAnswers(draft.manualAnswers || {})
          setEvidenceFiles((draft.evidenceFiles || []).map((file) => ({
            file,
            previewUrl: URL.createObjectURL(file),
          })))
        }
        setPendingSubmissions(submissions)
      })
      .catch((error) => {
        if (active) setStorageError(error.message || t.draftStorageError)
      })
      .finally(() => {
        if (active) setDraftReady(true)
      })
    return () => {
      active = false
    }
  }, [t.draftStorageError])

  useEffect(() => {
    if (!draftReady) return
    citizenIntakeStore.saveDraft('manual', {
      complaint,
      location,
      landmark,
      citizenCategory,
      priorityFacts,
      manualAnswers,
      evidenceFiles: evidenceFiles.map((item) => item.file),
    }).then(() => setStorageError('')).catch((error) => {
      setStorageError(error.message || t.draftStorageError)
    })
  }, [
    draftReady,
    complaint,
    location,
    landmark,
    citizenCategory,
    priorityFacts,
    manualAnswers,
    evidenceFiles,
    t.draftStorageError,
  ])

  const persistSubmission = useCallback(async (record) => {
    await citizenIntakeStore.saveSubmission(record)
    setPendingSubmissions((current) => {
      const withoutCurrent = current.filter((item) => item.id !== record.id)
      return [...withoutCurrent, record].sort((left, right) => left.createdAt - right.createdAt)
    })
  }, [])

  const resumeSubmission = useCallback(async (record) => {
    if (record.requiresExplicitConfirmation) {
      setReconfirmationSubmissionId(record.id)
      setSubmitNotice(t.confirmAgainRequired)
      return
    }
    if (record.retryAt && record.retryAt > Date.now()) {
      setSubmitNotice(t.rateLimitRetryWait)
      return
    }
    if (retryingSubmissionIds.current.has(record.id)) return
    retryingSubmissionIds.current.add(record.id)
    setSubmitting(true)
    setSubmitError('')
    setSubmitNotice(t.submissionRetrying)
    let current = { ...record, status: 'retrying', retryAt: null }
    try {
      await persistSubmission(current)
      if (typeof navigator !== 'undefined' && !navigator.onLine) {
        current = { ...current, status: 'pending' }
        await persistSubmission(current)
        setSubmitNotice(t.submissionPending)
        return
      }

      if (!current.confirmationToken) {
        const confirmation = await confirmGrievanceSubmission(
          current.submission,
          current.draftVersion,
          t
        )
        current = {
          ...current,
          submission: {
            ...current.submission,
            intake_session_id: confirmation.intake_session_id,
          },
          confirmationToken: confirmation.confirmation_token,
        }
        await persistSubmission(current)
      }

      let data
      try {
        data = await createGrievance({
          ...current.submission,
          confirmation_token: current.confirmationToken,
          photos: current.evidenceFiles || [],
        }, t)
      } catch (error) {
        if (error?.status !== 410) throw error
        current = {
          ...current,
          confirmationToken: null,
          status: 'failed',
          requiresExplicitConfirmation: true,
          retryAt: null,
          error: t.confirmAgainRequired,
        }
        await persistSubmission(current)
        setSubmitNotice(t.confirmAgainRequired)
        return
      }
      current = { ...current, status: 'submitted', grievanceId: data.grievance_id }
      setCreated(data)
      setPendingSubmissions((existing) => {
        const remaining = existing.filter((item) => item.id !== current.id)
        return [...remaining, current].sort((left, right) => left.createdAt - right.createdAt)
      })
      try {
        await persistSubmission(current)
      } catch (storageFailure) {
        setStorageError(storageFailure.message || t.draftStorageError)
      }
      if (data.grievance_id) {
        const credentialStored = saveTrackingCredential(data.grievance_id, data.tracking_credential)
        setTrackingCredential(data.tracking_credential || '')
        setTrackingCredentialStored(credentialStored)
        setGrievanceId(data.grievance_id)
        setRecentIds(saveRecentId(data.grievance_id))
      }
      setSubmitNotice(t.successTitle)
      setSubmitError('')
      if (current.clearManualDraft) {
        setComplaint('')
        setLocation('')
        setLandmark('')
        setCitizenCategory('')
        setPriorityFacts({
          reported_severity: null,
          reported_urgency: null,
          reported_affected_population: null,
        })
        setEvidenceFiles([])
        setManualAnswers({})
        setManualFieldErrors([])
        try {
          await citizenIntakeStore.removeDraft('manual')
        } catch (storageFailure) {
          setStorageError(storageFailure.message || t.draftStorageError)
        }
      }
    } catch (error) {
      current = {
        ...current,
        status: submissionFailureState(
          error,
          typeof navigator === 'undefined' || navigator.onLine
        ),
        retryAt: submissionRetryAt(error),
        error: resolveErrorMessage(error, t),
      }
      try {
        await persistSubmission(current)
      } catch (storageFailure) {
        setStorageError(storageFailure.message || t.draftStorageError)
      }
      if (current.status === 'pending') {
        setSubmitNotice(t.submissionPending)
        setSubmitError('')
      } else {
        setSubmitError(current.error)
        setSubmitNotice(t.submissionFailed)
      }
    } finally {
      retryingSubmissionIds.current.delete(record.id)
      setSubmitting(false)
    }
  }, [persistSubmission, t])

  async function reconfirmExpiredSubmission(record) {
    if (!record.requiresExplicitConfirmation) return
    if (record.retryAt && record.retryAt > Date.now()) {
      setSubmitNotice(t.rateLimitRetryWait)
      return
    }
    if (retryingSubmissionIds.current.has(record.id)) return
    retryingSubmissionIds.current.add(record.id)
    setSubmitting(true)
    setSubmitError('')
    let current = {
      ...record,
      confirmationToken: null,
      status: 'retrying',
      retryAt: null,
      requiresExplicitConfirmation: true,
    }
    let confirmationReceived = false
    try {
      await persistSubmission(current)
      const confirmation = await confirmGrievanceSubmission(
        current.submission,
        current.draftVersion,
        t
      )
      current = {
        ...current,
        submission: {
          ...current.submission,
          intake_session_id: confirmation.intake_session_id,
        },
        confirmationToken: confirmation.confirmation_token,
        requiresExplicitConfirmation: false,
        status: 'pending',
      }
      await persistSubmission(current)
      confirmationReceived = true
      setReconfirmationSubmissionId(null)
    } catch (error) {
      current = {
        ...current,
        confirmationToken: null,
        requiresExplicitConfirmation: true,
        status: submissionFailureState(
          error,
          typeof navigator === 'undefined' || navigator.onLine
        ),
        retryAt: submissionRetryAt(error),
        error: resolveErrorMessage(error, t),
      }
      try {
        await persistSubmission(current)
      } catch (storageFailure) {
        setStorageError(storageFailure.message || t.draftStorageError)
      }
      if (current.status === 'pending') {
        setSubmitNotice(current.retryAt ? t.rateLimitRetryWait : t.submissionPending)
      } else {
        setSubmitError(current.error)
        setSubmitNotice(t.submissionFailed)
      }
    } finally {
      retryingSubmissionIds.current.delete(record.id)
      setSubmitting(false)
    }
    if (confirmationReceived) await resumeSubmission(current)
  }

  useEffect(() => {
    const retryTimers = new Map()
    function retryPendingSubmissions() {
      if (typeof navigator !== 'undefined' && !navigator.onLine) return
      const now = Date.now()
      pendingSubmissions
        .filter(
          (record) =>
            record.status === 'pending' || record.status === 'retrying'
        )
        .forEach((record) => {
          if (record.retryAt && record.retryAt > now) {
            if (!retryTimers.has(record.id)) {
              const timeout = Math.min(record.retryAt - now, 2147483647)
              const timerId = window.setTimeout(() => {
                retryTimers.delete(record.id)
                automaticRetryAttemptedIds.current.delete(record.id)
                setRetryClock(Date.now())
              }, timeout)
              retryTimers.set(record.id, timerId)
            }
            return
          }
          if (record.retryAt && retryClock < record.retryAt) {
            setRetryClock(now)
          }
          if (!canAutomaticallyRetrySubmission(record)) return
          if (automaticRetryAttemptedIds.current.has(record.id)) return
          automaticRetryAttemptedIds.current.add(record.id)
          resumeSubmission(record)
        })
    }
    function allowRetryAfterDisconnect() {
      automaticRetryAttemptedIds.current.clear()
    }
    window.addEventListener('online', retryPendingSubmissions)
    window.addEventListener('offline', allowRetryAfterDisconnect)
    retryPendingSubmissions()
    return () => {
      window.removeEventListener('online', retryPendingSubmissions)
      window.removeEventListener('offline', allowRetryAfterDisconnect)
      retryTimers.forEach((timerId) => window.clearTimeout(timerId))
    }
  }, [pendingSubmissions, resumeSubmission, retryClock])

  function handleNewComplaint() {
    setCreated(null)
    setSubmitError('')
    setSubmitNotice('')
    setCopiedId(false)
    setCopiedCredential(false)
  }

  async function registerConfirmedComplaint(
    complaintText,
    complaintLocation,
    extraHints = {}
  ) {
    setSubmitError('')
    setSubmitNotice('')
    setCopiedId(false)
    setCreated(null)
    const submission = {
      complaint_text: complaintText,
      ...(extraHints.problem ? { problem: extraHints.problem } : {}),
      location: complaintLocation,
      landmark: extraHints.landmark || null,
      citizen_category: extraHints.citizen_category || null,
      suggested_category: extraHints.suggested_category || null,
      policy_evidence_text: extraHints.policy_evidence_text || null,
      is_sensitive: Boolean(extraHints.is_sensitive),
      intake_session_id: extraHints.intake_session_id || newIntakeSessionId(),
      ...(extraHints.answers_json && Object.keys(extraHints.answers_json).length > 0
        ? { answers_json: extraHints.answers_json }
        : {}),
      ...priorityFacts,
    }
    const record = {
      id: submission.intake_session_id,
      createdAt: Date.now(),
      status: 'pending',
      submission,
      draftVersion: extraHints.draft_version || null,
      confirmationToken: null,
      evidenceFiles: evidenceFiles.map((item) => item.file),
      clearManualDraft: !extraHints.intake_session_id,
    }
    try {
      await persistSubmission(record)
      await resumeSubmission(record)
    } catch (error) {
      setStorageError(error.message || t.draftStorageError)
      setSubmitError(t.draftStorageError)
    }
  }

  function handlePriorityFactChange(field, value) {
    setPriorityFacts((current) => ({ ...current, [field]: value }))
  }

  const manualCategoryHint = citizenCategory.trim()

  const [prevManualCategoryHint, setPrevManualCategoryHint] = useState(manualCategoryHint)
  if (prevManualCategoryHint !== manualCategoryHint) {
    setPrevManualCategoryHint(manualCategoryHint)
    setManualAnswers({})
    setManualFieldErrors([])
    setManualFieldSchema(null)
  }

  useEffect(() => {
    if (!manualCategoryHint) return undefined
    let cancelled = false
    getIntakePolicyFields({ category: manualCategoryHint })
      .then((schema) => {
        if (!cancelled) setManualFieldSchema(schema)
      })
      .catch(() => {
        if (!cancelled) setManualFieldSchema({ active_policy: false, fields: [] })
      })
    return () => {
      cancelled = true
    }
  }, [manualCategoryHint])

  function handleManualAnswerChange(fieldId, value) {
    setManualAnswers((current) => ({ ...current, [fieldId]: value }))
    setManualFieldErrors((current) => current.filter((item) => item.field !== fieldId))
  }

  async function handleSubmit(event) {
    event.preventDefault()
    setSubmitError('')
    setSubmitNotice('')
    setCopiedId(false)

    const trimmedComplaint = complaint.trim()
    const trimmedLocation = location.trim()

    if (trimmedComplaint.length < 10) {
      setSubmitError(t.requiredComplaint)
      return
    }
    if (!trimmedLocation) {
      setSubmitError(t.requiredLocation)
      return
    }

    const category = citizenCategory.trim() || null
    const answerErrors = validateDynamicAnswersLocally(manualFieldSchema, manualAnswers)
    if (answerErrors.length > 0) {
      setManualFieldErrors(answerErrors)
      setSubmitError(t.dynamicAnswersIncomplete)
      return
    }
    await registerConfirmedComplaint(trimmedComplaint, trimmedLocation, {
      landmark: landmark.trim() || null,
      citizen_category: category,
      suggested_category: category,
      answers_json: manualAnswers,
    })
  }

  async function handleConfirmAiRegistration(structuredDraft, intakeSessionId, draftVersion, answersJson = null) {
    if (!structuredDraft) return
    await registerConfirmedComplaint(
      structuredDraft.complaint_text,
      structuredDraft.location,
      {
        problem: structuredDraft.problem || null,
        suggested_category: structuredDraft.tentative_category,
        policy_evidence_text: structuredDraft.policy_evidence_text || null,
        citizen_category: citizenCategory.trim() || null,
        landmark: landmark.trim() || null,
        is_sensitive: structuredDraft.is_sensitive,
        intake_session_id: intakeSessionId,
        draft_version: draftVersion,
        answers_json: answersJson,
      }
    )
  }

  async function runTrackLookup(idToFetch, credentialOverride = '') {
    const cleanId = idToFetch.trim()
    const credential =
      credentialOverride ||
      (cleanId === grievanceId ? trackingCredential : '') ||
      getTrackingCredential(cleanId)
    setTrackError('')
    setReopenError('')
    setReopenSuccess('')

    if (!cleanId) {
      setTracking(null)
      setTrackError(t.requiredId)
      return
    }

    setTrackingLoading(true)
    try {
      const data = await fetchFullGrievanceRecord(cleanId, credential, t)
      setTracking(data)
      if (credential) {
        saveTrackingCredential(cleanId, credential)
        setTrackingCredential(credential)
      } else {
        setTrackingCredential('')
      }
      setRecentIds(saveRecentId(data.grievance_id || cleanId))
    } catch (err) {
      setTracking(null)
      setTrackError(resolveErrorMessage(err, t))
    } finally {
      setTrackingLoading(false)
    }
  }

  function handleTrackSubmit(event) {
    event.preventDefault()
    runTrackLookup(grievanceId, trackingCredential)
  }

  function openTracking(id = grievanceId, credential = '') {
    setActiveTab('track')
    setGrievanceId(id)
    setTrackingCredential(
      credential || getTrackingCredential(id)
    )
    setTrackError('')
    setReopenError('')
    setReopenSuccess('')
    if (id && id.trim()) {
      runTrackLookup(id, credential)
    }
  }

  async function handleReopenSubmit(event) {
    event.preventDefault()
    if (!tracking?.grievance_id) return

    setReopenError('')
    setReopenSuccess('')

    const trimmedReason = reopenReason.trim()
    if (trimmedReason.length < 5) {
      setReopenError(t.requiredReopenReason)
      return
    }

    setReopenLoading(true)
    try {
      const credential =
        trackingCredential || getTrackingCredential(tracking.grievance_id)
      if (!credential) {
        setReopenError(t.trackingCredentialRequired)
        return
      }
      await reopenGrievance(tracking.grievance_id, trimmedReason, credential, t)
      const refreshed = await fetchFullGrievanceRecord(
        tracking.grievance_id,
        credential,
        t
      )
      setTracking(refreshed)
      setReopenReason('')
      setReopenSuccess(t.reopenSuccess)
    } catch (err) {
      setReopenError(resolveErrorMessage(err, t))
    } finally {
      setReopenLoading(false)
    }
  }

  async function handleCopyId(id) {
    if (!id) return
    try {
      await navigator.clipboard.writeText(id)
      setCopiedId(true)
      setTimeout(() => setCopiedId(false), 2000)
    } catch {
      setCopiedId(false)
    }
  }

  async function handleCopyTrackingCredential(credential) {
    if (!credential) return
    try {
      await navigator.clipboard.writeText(credential)
      setCopiedCredential(true)
      setTimeout(() => setCopiedCredential(false), 2000)
    } catch {
      setCopiedCredential(false)
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#top" aria-label={`${t.brandName} · ${t.portalLabel}`}>
          <BridgeMark className="brand-mark" />
          <span className="brand-copy">
            <strong>{t.brandName}</strong>
            <small>{t.tagline}</small>
          </span>
        </a>

        <div className="topbar-right">
          <label className="language-label" htmlFor="language-select">
            {t.language}
          </label>
          <select
            id="language-select"
            className="language-select"
            value={language}
            onChange={(event) => setLanguage(event.target.value)}
            aria-label={t.language}
          >
            <option value="en">English</option>
            <option value="hi">हिन्दी</option>
            <option value="mr">मराठी</option>
          </select>
          <span className="secure-indicator">
            <span className="secure-dot" /> {t.servicePortal}
          </span>
          <a
            href="/admin"
            className="admin-route-link"
            onClick={(event) => {
              event.preventDefault()
              onOpenAdmin()
            }}
          >
            JanSetu Command Center
          </a>
        </div>
      </header>

      <main id="top">
        <section className="hero-section">
          <div className="hero-copy">
            <div className="eyebrow">
              <span className="eyebrow-line" />
              {t.eyebrow}
            </div>
            <h1>{t.title}</h1>
            <p>{t.subtitle}</p>
            <div className="hero-proof">
              <span>
                <b>01</b> {t.feature1Title}
              </span>
              <span>
                <b>02</b> {t.feature2Title}
              </span>
              <span>
                <b>03</b> {t.feature3Title}
              </span>
            </div>
          </div>

          <div className="hero-art" aria-hidden="true">
            <div className="art-orbit orbit-one" />
            <div className="art-orbit orbit-two" />
            <div className="art-building">
              <div className="building-roof" />
              <div className="building-top">
                <span />
                <span />
                <span />
              </div>
              <div className="building-columns">
                <i />
                <i />
                <i />
                <i />
              </div>
              <div className="building-base" />
            </div>
            <div className="art-leaf leaf-one">✦</div>
            <div className="art-leaf leaf-two">✦</div>
            <div className="art-caption">
              JANSETU AI <strong>•</strong> {t.portalLabel.toUpperCase()}
            </div>
          </div>
        </section>

        <section className="feature-row" aria-label="Portal features">
          <article className="feature-card">
            <span className="feature-icon icon-access">Aa</span>
            <div>
              <h3>{t.feature1Title}</h3>
              <p>{t.feature1Text}</p>
            </div>
          </article>
          <article className="feature-card">
            <span className="feature-icon icon-track">↗</span>
            <div>
              <h3>{t.feature2Title}</h3>
              <p>{t.feature2Text}</p>
            </div>
          </article>
          <article className="feature-card">
            <span className="feature-icon icon-account">✓</span>
            <div>
              <h3>{t.feature3Title}</h3>
              <p>{t.feature3Text}</p>
            </div>
          </article>
        </section>

        <section className="workspace-section">
          <div className="section-heading">
            <div>
              <div className="eyebrow">
                <span className="eyebrow-line" />
                {t.deskEyebrow}
              </div>
              <h2>{t.deskHeading}</h2>
            </div>
            <div className="service-hours">
              <span className="service-pulse" /> {t.onlineBadge}
            </div>
          </div>

          <div className="workspace-card">
            <div className="tabs" role="tablist" aria-label={t.portalLabel}>
              <button
                type="button"
                className={`tab-button ${activeTab === 'submit' ? 'active' : ''}`}
                onClick={() => setActiveTab('submit')}
                role="tab"
                aria-selected={activeTab === 'submit'}
              >
                <span className="tab-number">01</span>
                {t.submitTab}
              </button>
              <button
                type="button"
                className={`tab-button ${activeTab === 'track' ? 'active' : ''}`}
                onClick={() => setActiveTab('track')}
                role="tab"
                aria-selected={activeTab === 'track'}
              >
                <span className="tab-number">02</span>
                {t.trackTab}
              </button>
            </div>

            {activeTab === 'submit' ? (
              <div className="submission-flow">
                {(storageError || pendingSubmissions.length > 0) && (
                  <section className="citizen-submission-status" aria-live="polite">
                    {storageError && (
                      <p className="alert alert-error" role="alert">{storageError}</p>
                    )}
                    {pendingSubmissions.map((record) => {
                      const retryDeferred = record.retryAt && retryClock < record.retryAt
                      const showReconfirmation =
                        reconfirmationSubmissionId === record.id
                      return (
                        <div className="citizen-submission-status-row" key={record.id}>
                          <span>
                            {record.requiresExplicitConfirmation
                              ? t.confirmAgainRequired
                              : record.status === 'retrying'
                                ? t.submissionRetrying
                                : record.status === 'submitted'
                                  ? `${t.submissionSubmitted}: ${record.grievanceId}`
                                  : record.status === 'failed'
                                    ? `${t.submissionFailed}: ${record.error || ''}`
                                    : t.submissionPending}
                          </span>
                          {retryDeferred && !record.requiresExplicitConfirmation && (
                            <small role="status">{t.rateLimitRetryWait}</small>
                          )}
                          {!record.requiresExplicitConfirmation &&
                            (record.status === 'pending' ||
                              record.status === 'retrying' ||
                              record.status === 'failed') && (
                            <button
                              type="button"
                              className="text-button"
                              disabled={submitting || retryDeferred}
                              onClick={() => resumeSubmission(record)}
                            >
                              {t.submissionRetryButton}
                            </button>
                          )}
                          {record.requiresExplicitConfirmation && (
                            <div className="citizen-reconfirmation">
                              <button
                                type="button"
                                className="text-button"
                                aria-expanded={showReconfirmation}
                                aria-controls={`reconfirm-${record.id}`}
                                onClick={() => setReconfirmationSubmissionId(
                                  showReconfirmation ? null : record.id
                                )}
                              >
                                {t.reviewAndReconfirm}
                              </button>
                              {showReconfirmation && (
                                <div
                                  id={`reconfirm-${record.id}`}
                                  className="citizen-reconfirmation-details"
                                >
                                  <p>{t.confirmAgainRequired}</p>
                                  <dl>
                                    <div>
                                      <dt>{t.summaryOriginal}</dt>
                                      <dd>{record.submission.complaint_text || '—'}</dd>
                                    </div>
                                    <div>
                                      <dt>{t.summaryLocation}</dt>
                                      <dd>{record.submission.location || '—'}</dd>
                                    </div>
                                    {record.submission.landmark && (
                                      <div>
                                        <dt>{t.submissionLandmark}</dt>
                                        <dd>{record.submission.landmark}</dd>
                                      </div>
                                    )}
                                    <div>
                                      <dt>{t.summaryCategory}</dt>
                                      <dd>
                                        {record.submission.citizen_category ||
                                          record.submission.suggested_category ||
                                          '—'}
                                      </dd>
                                    </div>
                                    {Object.entries(record.submission.answers_json || {}).map(
                                      ([field, value]) => (
                                        <div key={field}>
                                          <dt>{t.submissionAnswers}: {field}</dt>
                                          <dd>
                                            {typeof value === 'object'
                                              ? JSON.stringify(value)
                                              : String(value)}
                                          </dd>
                                        </div>
                                      )
                                    )}
                                    {(record.evidenceFiles || []).length > 0 && (
                                      <div>
                                        <dt>{t.savedAttachments}</dt>
                                        <dd>
                                          <ul>
                                            {record.evidenceFiles.map((file, index) => (
                                              <li key={`${file.name || 'attachment'}-${index}`}>
                                                {file.name || t.savedAttachment}
                                              </li>
                                            ))}
                                          </ul>
                                        </dd>
                                      </div>
                                    )}
                                  </dl>
                                  {retryDeferred && (
                                    <p role="status">{t.rateLimitRetryWait}</p>
                                  )}
                                  <button
                                    type="button"
                                    className="primary-button"
                                    disabled={submitting || retryDeferred}
                                    onClick={() => reconfirmExpiredSubmission(record)}
                                  >
                                    {t.confirmAndRetrySubmission}
                                  </button>
                                  <button
                                    type="button"
                                    className="text-button"
                                    disabled={submitting}
                                    onClick={() => setReconfirmationSubmissionId(null)}
                                  >
                                    {t.cancelReview}
                                  </button>
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </section>
                )}
                <div id="ai-intake-panel" hidden={showManualForm}>
                  <div className="panel-grid ai-primary-grid">
                    <ChatIntakePanel
                      t={t}
                      language={language}
                      created={created}
                      submittingRegistration={submitting}
                      priorityFacts={priorityFacts}
                      onPriorityFactChange={handlePriorityFactChange}
                      onConfirmAiRegistration={handleConfirmAiRegistration}
                      onNewComplaint={handleNewComplaint}
                      trackingCredentialStored={trackingCredentialStored}
                    />
                  </div>
                  <div className="manual-form-option">
                    <p>{t.manualFormAlternativeHint}</p>
                    <button
                      type="button"
                      className="secondary-button"
                      aria-controls="manual-form-panel"
                      aria-expanded={showManualForm}
                      onClick={() => setShowManualForm(true)}
                    >
                      {t.useManualFormInstead}
                    </button>
                  </div>
                </div>

                <div
                  id="manual-form-panel"
                  className="manual-form-panel"
                  hidden={!showManualForm}
                >
                  <div className="manual-form-toolbar">
                    <div>
                      <span className="form-kicker">{t.manualFormKicker}</span>
                      <p>{t.manualFormNotice}</p>
                    </div>
                    <button
                      type="button"
                      className="secondary-button"
                      aria-controls="ai-intake-panel"
                      aria-expanded={!showManualForm}
                      onClick={() => setShowManualForm(false)}
                    >
                      {t.useAiChatInstead}
                    </button>
                  </div>
                  <div className="manual-form-container">
                    <form className="complaint-form" onSubmit={handleSubmit}>
                      <div className="form-title-row">
                        <div>
                          <span className="form-kicker">{t.newRequestKicker}</span>
                          <h3>{t.manualFormTitle}</h3>
                        </div>
                        <span className="step-count">{t.stepBadge}</span>
                      </div>

                      <label htmlFor="complaint">
                        {t.complaintLabel}
                        <span className="required">*</span>
                      </label>
                      <textarea
                        id="complaint"
                        value={complaint}
                        onChange={(event) => setComplaint(event.target.value)}
                        placeholder={t.complaintPlaceholder}
                        rows="5"
                        maxLength="5000"
                      />
                      <div className="field-meta">
                        <span>{t.languagesSupported}</span>
                        <span>{complaint.length}/5000</span>
                      </div>

                      <label htmlFor="citizen-category">{t.categoryLabel}</label>
                      <div className="input-with-icon">
                        <span aria-hidden="true">▦</span>
                        <input
                          id="citizen-category"
                          value={citizenCategory}
                          onChange={(event) => setCitizenCategory(event.target.value)}
                          placeholder={t.categoryPlaceholder}
                          maxLength="120"
                        />
                      </div>

                      <label htmlFor="location">
                        {t.locationLabel}
                        <span className="required">*</span>
                      </label>
                      <div className="input-with-icon">
                        <span aria-hidden="true">⌖</span>
                        <input
                          id="location"
                          value={location}
                          onChange={(event) => setLocation(event.target.value)}
                          placeholder={t.locationPlaceholder}
                          maxLength="300"
                        />
                      </div>
                      <p className="field-hint">ⓘ {t.locationHint}</p>

                      <label htmlFor="landmark">{t.landmarkLabel}</label>
                      <div className="input-with-icon">
                        <span aria-hidden="true">⌖</span>
                        <input
                          id="landmark"
                          value={landmark}
                          onChange={(event) => setLandmark(event.target.value)}
                          placeholder={t.landmarkPlaceholder}
                          maxLength="300"
                        />
                      </div>

                      <PriorityImpactFields
                        t={t}
                        values={priorityFacts}
                        onChange={handlePriorityFactChange}
                        idPrefix="form-priority"
                        disabled={submitting}
                      />

                      <DynamicIntakeFields
                        t={t}
                        schema={manualFieldSchema}
                        values={manualAnswers}
                        errors={manualFieldErrors}
                        onChange={handleManualAnswerChange}
                        disabled={submitting}
                        idPrefix="manual-dynamic"
                      />

                      <EvidenceUploadField
                        t={t}
                        files={evidenceFiles}
                        onFilesChange={setEvidenceFiles}
                        disabled={submitting}
                      />

                      {submitError && (
                        <div className="alert alert-error" role="alert">
                          {submitError}
                        </div>
                      )}
                      {storageError && (
                        <div className="alert alert-error" role="alert">
                          {storageError}
                        </div>
                      )}
                      {submitNotice && (
                        <div className="alert alert-success" role="status">
                          {submitNotice}
                        </div>
                      )}

                      <div className="form-actions">
                        <button className="primary-button" type="submit" disabled={submitting}>
                          {submitting ? t.submitting : t.submitButton}
                          <span aria-hidden="true">↗</span>
                        </button>
                        <button
                          className="text-button"
                          type="button"
                          onClick={() => {
                            if (!window.confirm(t.draftClearConfirm)) return
                            setComplaint('')
                            setLocation('')
                            setLandmark('')
                            setCitizenCategory('')
                            setPriorityFacts({
                              reported_severity: null,
                              reported_urgency: null,
                              reported_affected_population: null,
                            })
                            setEvidenceFiles([])
                            setManualAnswers({})
                            setManualFieldErrors([])
                            setSubmitError('')
                            setSubmitNotice('')
                            setCreated(null)
                            setCopiedId(false)
                            setCopiedCredential(false)
                          }}
                        >
                          {t.clearButton}
                        </button>
                      </div>

                      {created && (
                        <div className="created-card">
                          <div className="created-check" aria-hidden="true">
                            ✓
                          </div>
                          <div className="created-content">
                            <strong>{t.successTitle}</strong>
                            <p>{t.successText}</p>
                            <div className="created-id-row">
                              <code>{created.grievance_id}</code>
                              <button
                                type="button"
                                className="copy-id-btn"
                                onClick={() => handleCopyId(created.grievance_id)}
                              >
                                {copiedId ? t.copiedId : t.copyId}
                              </button>
                            </div>
                            <p className="field-hint">
                              <strong>{t.currentStatus}:</strong> {created.status} ·{' '}
                              <strong>{t.category}:</strong> {created.category}
                              {created.department && created.department !== 'Pending Policy Check'
                                ? ` · ${t.department}: ${created.department}`
                                : ''}
                            </p>
                            {created.tracking_credential ? (
                              <div className="tracking-credential-card" role="status">
                                <strong>{t.trackingCredentialTitle}</strong>
                                <p>{t.trackingCredentialWarning}</p>
                                <div className="tracking-credential-row">
                                  <code>{created.tracking_credential}</code>
                                  <button
                                    type="button"
                                    className="copy-id-btn"
                                    onClick={() =>
                                      handleCopyTrackingCredential(created.tracking_credential)
                                    }
                                  >
                                    {copiedCredential ? t.copiedCredential : t.copyCredential}
                                  </button>
                                </div>
                                {!trackingCredentialStored && (
                                  <p className="tracking-storage-warning">
                                    {t.trackingCredentialStorageWarning}
                                  </p>
                                )}
                              </div>
                            ) : (
                              <p className="tracking-storage-warning" role="alert">
                                {t.trackingCredentialMissing}
                              </p>
                            )}
                            <button
                              type="button"
                              className="created-track"
                              onClick={() =>
                                openTracking(
                                  created.grievance_id,
                                  created.tracking_credential
                                )
                              }
                            >
                              {t.trackNow} →
                            </button>
                          </div>
                        </div>
                      )}
                    </form>
                  </div>
                </div>
              </div>
            ) : (
              <TrackingPanel
                t={t}
                language={language}
                grievanceId={grievanceId}
                trackingCredential={trackingCredential}
                onTrackingCredentialChange={setTrackingCredential}
                onGrievanceIdChange={(id) => {
                  setGrievanceId(id)
                  setTrackingCredential(getTrackingCredential(id.trim()))
                }}
                onTrackSubmit={handleTrackSubmit}
                onRefresh={() => runTrackLookup(tracking?.grievance_id || grievanceId)}
                tracking={tracking}
                trackingLoading={trackingLoading}
                error={trackError}
                recentIds={recentIds}
                onSelectRecentId={(id) => {
                  setGrievanceId(id)
                  runTrackLookup(id)
                }}
                reopenReason={reopenReason}
                onReopenReasonChange={setReopenReason}
                onReopenSubmit={handleReopenSubmit}
                reopenLoading={reopenLoading}
                reopenError={reopenError}
                reopenSuccess={reopenSuccess}
              />
            )}
          </div>
        </section>
      </main>

      <footer className="footer">
        <div className="footer-brand">
          <BridgeMark className="footer-mark" />
          <strong>{t.brandName}</strong>
        </div>
        <p>
          {t.tagline} · {t.footerNote}
        </p>
        <a
          href="/admin"
          className="footer-admin-link"
          onClick={(event) => {
            event.preventDefault()
            onOpenAdmin()
          }}
        >
          JanSetu Command Center →
        </a>
        <span className="footer-right">{t.footerRight}</span>
      </footer>
    </div>
  )
}

function isAdminPath(pathname) {
  return pathname === '/admin' || pathname.startsWith('/admin/')
}

function App() {
  const [pathname, setPathname] = useState(() => window.location.pathname)
  const [staffUser, setStaffUser] = useState(null)
  const [staffAuthState, setStaffAuthState] = useState('idle')
  const [sessionExpired, setSessionExpired] = useState(false)

  useEffect(() => {
    function handlePopState() {
      setPathname(window.location.pathname)
    }
    window.addEventListener('popstate', handlePopState)
    return () => window.removeEventListener('popstate', handlePopState)
  }, [])

  useEffect(() => {
    if (!isAdminPath(pathname)) return undefined
    let cancelled = false

    async function verifyStaffSession() {
      await Promise.resolve()
      if (cancelled) return
      if (!getAccessToken()) {
        setStaffUser(null)
        setStaffAuthState('ready')
        return
      }

      setStaffAuthState('checking')
      try {
        const user = await getCurrentStaffUser()
        if (cancelled) return
        if (isStaffRole(user.role)) {
          setStaffUser(user)
          setSessionExpired(false)
        } else {
          clearStaffSession()
          setStaffUser(null)
        }
      } catch (error) {
        if (cancelled) return
        clearStaffSession()
        setStaffUser(null)
        setSessionExpired(error.code === 'AUTH_SESSION_EXPIRED')
      } finally {
        if (!cancelled) setStaffAuthState('ready')
      }
    }

    verifyStaffSession()

    return () => {
      cancelled = true
    }
  }, [pathname])

  useEffect(() => {
    const eventName = getStaffSessionExpiredEventName()
    function handleSessionExpired() {
      setStaffUser(null)
      setSessionExpired(true)
      setStaffAuthState('ready')
    }
    window.addEventListener(eventName, handleSessionExpired)
    return () => window.removeEventListener(eventName, handleSessionExpired)
  }, [])

  function navigateTo(nextPath) {
    if (window.location.pathname !== nextPath) {
      window.history.pushState({}, '', nextPath)
      setPathname(nextPath)
      window.scrollTo({ top: 0, behavior: 'auto' })
    }
  }

  if (isAdminPath(pathname)) {
    if (staffAuthState === 'checking' || staffAuthState === 'idle') {
      return (
        <main className="staff-login-shell" role="status">
          <div className="staff-login-card">Verifying staff session…</div>
        </main>
      )
    }
    if (!staffUser || !isStaffRole(staffUser.role)) {
      return (
        <StaffLogin
          sessionExpired={sessionExpired}
          onNavigateCitizen={() => navigateTo('/')}
          onAuthenticated={(user) => {
            setStaffUser(user)
            setStaffAuthState('ready')
            setSessionExpired(false)
          }}
        />
      )
    }
    return (
      <AdminDashboard
        user={staffUser}
        onLogout={() => {
          clearStaffSession()
          setStaffUser(null)
          setSessionExpired(false)
          setStaffAuthState('ready')
        }}
        onNavigateCitizen={() => navigateTo('/')}
      />
    )
  }

  return <CitizenPortal onOpenAdmin={() => navigateTo('/admin')} />
}

export default App
