import { useCallback, useEffect, useRef, useState } from 'react'
import { getIntakePolicyFields, sendIntakeMessage } from '../api/grievances'
import { DynamicIntakeFields } from './DynamicIntakeFields'
import { validateDynamicAnswersLocally } from './dynamicAnswers'
import { resolveIntakeDispatch } from './intakeRequest'
import {
  citizenIntakeStore,
  responseReminderIsDue,
  submissionRetryAt,
} from '../citizenIntakeStore'
import { PriorityImpactFields } from './PriorityImpactFields'
import {
  createSpeechRecognition,
  DEFAULT_VOICE_LANGUAGE,
  getSpeechRecognitionConstructor,
  normalizeRecognitionError,
  VOICE_LANGUAGES,
} from './speechRecognition'

const LANGUAGE_HINT_MAP = {
  en: 'English',
  hi: 'Hindi',
  mr: 'Marathi',
}

export function ChatIntakePanel({
  t,
  language,
  created,
  submittingRegistration,
  priorityFacts,
  onPriorityFactChange,
  onConfirmAiRegistration,
  onNewComplaint,
  trackingCredentialStored = true,
}) {
  const [chatInput, setChatInput] = useState('')
  const [turns, setTurns] = useState([])
  const [sessionId, setSessionId] = useState(null)
  const [latestResult, setLatestResult] = useState(null)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiError, setAiError] = useState('')
  const [pendingRetry, setPendingRetry] = useState(null)
  const [pendingRetryAt, setPendingRetryAt] = useState(null)
  const [correctionMode, setCorrectionMode] = useState(false)
  const [credentialCopied, setCredentialCopied] = useState(false)
  const [voiceLanguage, setVoiceLanguage] = useState(DEFAULT_VOICE_LANGUAGE)
  const [voiceState, setVoiceState] = useState('idle')
  const [voiceError, setVoiceError] = useState('')
  const [fieldSchema, setFieldSchema] = useState(null)
  const [dynamicAnswers, setDynamicAnswers] = useState({})
  const [dynamicErrors, setDynamicErrors] = useState([])
  const [chatDraftLoaded, setChatDraftLoaded] = useState(false)
  const [awaitingResponseSince, setAwaitingResponseSince] = useState(null)
  const [responseReminderVisible, setResponseReminderVisible] = useState(false)
  const inputRef = useRef(null)
  const recognitionRef = useRef(null)
  const automaticChatRetryKeys = useRef(new Set())
  const translationRef = useRef(t)
  const speechRecognitionSupported = Boolean(getSpeechRecognitionConstructor())
  const voiceActive = voiceState !== 'idle'

  useEffect(() => {
    translationRef.current = t
  }, [t])

  useEffect(() => {
    let active = true
    citizenIntakeStore.loadDraft('chat')
      .then((draft) => {
        if (!active || !draft) return
        setChatInput(draft.chatInput || '')
        setTurns(draft.turns || [])
        setSessionId(draft.sessionId || null)
        setLatestResult(draft.latestResult || null)
        setPendingRetry(draft.pendingRetry || null)
        setPendingRetryAt(draft.pendingRetryAt || null)
        setDynamicAnswers(draft.dynamicAnswers || {})
        setAwaitingResponseSince(draft.awaitingResponseSince || null)
      })
      .catch((error) => {
        if (active) setAiError(error.message || translationRef.current.draftStorageError)
      })
      .finally(() => {
        if (active) setChatDraftLoaded(true)
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (!chatDraftLoaded) return
    citizenIntakeStore.saveDraft('chat', {
      chatInput,
      turns,
      sessionId,
      latestResult,
      pendingRetry,
      pendingRetryAt,
      dynamicAnswers,
      awaitingResponseSince,
    }).catch((error) => setAiError(error.message || translationRef.current.draftStorageError))
  }, [
    chatDraftLoaded,
    chatInput,
    turns,
    sessionId,
    latestResult,
    pendingRetry,
    pendingRetryAt,
    dynamicAnswers,
    awaitingResponseSince,
  ])

  useEffect(() => {
    const updateReminder = () => {
      setResponseReminderVisible(responseReminderIsDue(awaitingResponseSince))
    }
    updateReminder()
    if (!awaitingResponseSince) return undefined
    const timerId = window.setInterval(updateReminder, 60 * 1000)
    return () => window.clearInterval(timerId)
  }, [awaitingResponseSince])

  useEffect(
    () => () => {
      const recognition = recognitionRef.current
      if (!recognition) return
      recognition.onstart = null
      recognition.onresult = null
      recognition.onerror = null
      recognition.onend = null
      recognition.abort()
    },
    [],
  )

  function getVoiceErrorMessage(code) {
    switch (code) {
      case 'not-allowed':
      case 'service-not-allowed':
      case 'NotAllowedError':
        return t.voicePermissionDenied
      case 'audio-capture':
        return t.voiceMicrophoneUnavailable
      case 'no-speech':
        return t.voiceNoSpeech
      case 'network':
        return t.voiceNetworkError
      default:
        return t.voiceGenericError
    }
  }

  function handleVoiceInput() {
    if (voiceActive) {
      if (voiceState === 'stopping') return
      setVoiceState('stopping')
      try {
        recognitionRef.current?.stop()
      } catch (error) {
        recognitionRef.current = null
        setVoiceState('idle')
        setVoiceError(getVoiceErrorMessage(normalizeRecognitionError(error)))
      }
      return
    }

    setVoiceError('')
    const recognition = createSpeechRecognition({
      language: voiceLanguage,
      onTranscript: (transcript) => {
        setChatInput((current) => {
          const existingText = current.trimEnd()
          return existingText ? `${existingText} ${transcript}` : transcript
        })
        inputRef.current?.focus()
      },
      onError: (code) => setVoiceError(getVoiceErrorMessage(code)),
      onListeningChange: (listening) => {
        setVoiceState(listening ? 'listening' : 'idle')
        if (!listening) recognitionRef.current = null
      },
      onNoTranscript: () => setVoiceError(t.voiceNoSpeech),
    })

    if (!recognition) {
      setVoiceError(t.voiceUnsupported)
      return
    }

    recognitionRef.current = recognition
    setVoiceState('starting')

    try {
      recognition.start()
    } catch (error) {
      recognitionRef.current = null
      setVoiceState('idle')
      setVoiceError(getVoiceErrorMessage(normalizeRecognitionError(error)))
    }
  }

  const dispatchIntakeRequest = useCallback(async (payload) => {
    setAiError('')
    setAiLoading(true)

    try {
      const result = await sendIntakeMessage(payload, t)

      setPendingRetry(null)
      setPendingRetryAt(null)
      setSessionId(result.session_id || payload.session_id || null)
      setLatestResult(result)
      setAwaitingResponseSince(
        result.requires_clarification ? Date.now() : null
      )
      setTurns((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: 'assistant',
          content: result.assistant_response,
          detectedLanguage: result.detected_language,
          missingFields: result.missing_fields || [],
          requiresClarification: result.requires_clarification,
        },
      ])
    } catch (err) {
      let msg = t.genericError
      if (err?.message === 'TIMEOUT_ERROR' || err?.status === 504) {
        msg = err?.status === 504 && err?.message ? err.message : t.chatTimeoutError
      } else if (err?.message === 'NETWORK_ERROR') {
        msg = t.networkError
      } else if (err?.message) {
        msg = err.message
      }

      setPendingRetry(payload)
      setPendingRetryAt(submissionRetryAt(err))
      setAiError(msg)
    } finally {
      setAiLoading(false)
    }
  }, [t])

  useEffect(() => {
    const retryKey = pendingRetry ? JSON.stringify(pendingRetry) : null
    let retryTimerId = null
    function retryPendingChatMessage() {
      if (!retryKey || aiLoading || !navigator.onLine) return
      if (pendingRetryAt && pendingRetryAt > Date.now()) {
        if (retryTimerId !== null) window.clearTimeout(retryTimerId)
        const delay = Math.min(pendingRetryAt - Date.now(), 2147483647)
        retryTimerId = window.setTimeout(() => {
          retryTimerId = null
          if (Date.now() < pendingRetryAt) {
            retryPendingChatMessage()
            return
          }
          automaticChatRetryKeys.current.delete(retryKey)
          setPendingRetryAt(null)
        }, delay)
        return
      }
      if (!automaticChatRetryKeys.current.has(retryKey)) {
        automaticChatRetryKeys.current.add(retryKey)
        dispatchIntakeRequest(pendingRetry)
      }
    }
    function allowRetryAfterDisconnect() {
      automaticChatRetryKeys.current.clear()
    }
    window.addEventListener('online', retryPendingChatMessage)
    window.addEventListener('offline', allowRetryAfterDisconnect)
    if (pendingRetry && navigator.onLine) retryPendingChatMessage()
    return () => {
      window.removeEventListener('online', retryPendingChatMessage)
      window.removeEventListener('offline', allowRetryAfterDisconnect)
      if (retryTimerId !== null) window.clearTimeout(retryTimerId)
    }
  }, [pendingRetry, pendingRetryAt, aiLoading, dispatchIntakeRequest])

  async function handleSendMessage(event) {
    event.preventDefault()
    const trimmed = chatInput.trim()
    if (!trimmed || aiLoading) return

    setCorrectionMode(false)

    // If a previous send failed without an assistant reply, drop the unanswered user bubble
    // so conversation_history never contains duplicate or orphaned turns.
    const baseTurns = pendingRetry ? turns.slice(0, -1) : turns

    // A completed registration means the backend intake session was consumed;
    // the next message is a new complaint and must start a fresh session.
    const dispatchPlan = resolveIntakeDispatch({
      turns: baseTurns,
      sessionId,
      created,
    })
    if (dispatchPlan.startNewComplaint) {
      onNewComplaint?.()
    }

    const optimisticUserTurn = {
      id: `u-${Date.now()}`,
      role: 'citizen',
      content: trimmed,
    }

    setTurns([...dispatchPlan.nextTurns, optimisticUserTurn])
    setChatInput('')
    setPendingRetry(null)
    setPendingRetryAt(null)
    setAwaitingResponseSince(null)
    if (dispatchPlan.startNewComplaint) {
      setLatestResult(null)
      setSessionId(null)
    }

    await dispatchIntakeRequest({
      message: trimmed,
      conversation_history: dispatchPlan.conversationHistory,
      session_id: dispatchPlan.sessionId,
      preferred_language: LANGUAGE_HINT_MAP[language] || 'English',
    })
  }

  async function handleRetry() {
    if (!pendingRetry || aiLoading) return
    if (pendingRetryAt) {
      setAiError(t.rateLimitRetryWait)
      return
    }
    automaticChatRetryKeys.current.delete(JSON.stringify(pendingRetry))
    await dispatchIntakeRequest(pendingRetry)
  }

  function handleResetChat() {
    if (turns.length > 0 && !window.confirm(t.chatResetConfirm)) return
    onNewComplaint?.()
    setTurns([])
    setSessionId(null)
    setLatestResult(null)
    setAiError('')
    setPendingRetry(null)
    setPendingRetryAt(null)
    setCorrectionMode(false)
    setChatInput('')
    setAwaitingResponseSince(null)
    setResponseReminderVisible(false)
  }

  function handleSelectTopic(starter) {
    setChatInput((prev) => (prev.trim() ? prev : starter))
    inputRef.current?.focus()
  }

  function handleRequestCorrection() {
    setCorrectionMode(true)
    inputRef.current?.focus()
  }

  async function handleCopyCredential(credential) {
    if (!credential) return
    try {
      await navigator.clipboard.writeText(credential)
      setCredentialCopied(true)
      setTimeout(() => setCredentialCopied(false), 2000)
    } catch {
      setCredentialCopied(false)
    }
  }

  const showSummaryCard =
    latestResult?.ready_for_confirmation &&
    latestResult?.structured_draft &&
    !created

  const summaryCategory = latestResult?.suggested_category || null
  const summarySessionKey = latestResult?.session_id || latestResult?.draft_version || null
  const summaryResetKey =
    showSummaryCard && summaryCategory
      ? `${summarySessionKey ?? ''}|${summaryCategory}`
      : null

  const [prevSummaryResetKey, setPrevSummaryResetKey] = useState(summaryResetKey)
  if (prevSummaryResetKey !== summaryResetKey) {
    setPrevSummaryResetKey(summaryResetKey)
    setDynamicAnswers({})
    setDynamicErrors([])
    setFieldSchema(null)
  }

  useEffect(() => {
    if (!summaryResetKey || !summaryCategory) return undefined
    let cancelled = false
    getIntakePolicyFields({ category: summaryCategory })
      .then((schema) => {
        if (!cancelled) setFieldSchema(schema)
      })
      .catch(() => {
        if (!cancelled) setFieldSchema({ active_policy: false, fields: [] })
      })
    return () => {
      cancelled = true
    }
  }, [summaryResetKey, summaryCategory])

  function handleDynamicAnswerChange(fieldId, value) {
    setDynamicAnswers((current) => ({ ...current, [fieldId]: value }))
    setDynamicErrors((current) => current.filter((item) => item.field !== fieldId))
  }

  function handleConfirmWithAnswers() {
    if (!latestResult) return
    const errors = validateDynamicAnswersLocally(fieldSchema, dynamicAnswers)
    if (errors.length > 0) {
      setDynamicErrors(errors)
      setAiError(t.dynamicAnswersIncomplete)
      return
    }
    setDynamicErrors([])
    setAiError('')
    onConfirmAiRegistration(
      latestResult.structured_draft,
      latestResult.session_id,
      latestResult.draft_version,
      dynamicAnswers,
    )
  }

  return (
    <aside className="assistant-panel" aria-label={t.assistantLabel}>
      <div className="assistant-heading">
        <div className="assistant-avatar" aria-hidden="true">
          ✦
        </div>
        <div>
          <strong>{t.assistantLabel}</strong>
          <span>
            <i />
            {latestResult?.model_used ? `${latestResult.model_used} · LangGraph` : t.assistantState}
          </span>
        </div>
        <div className="assistant-heading-right">
          {turns.length > 0 && (
            <button
              type="button"
              className="chat-reset-btn"
              onClick={handleResetChat}
              disabled={aiLoading}
            >
              {t.chatResetButton}
            </button>
          )}
          <span className="prototype-badge">{t.agentSlotBadge}</span>
        </div>
      </div>

      <div className="chat-area">
        <div className="chat-date">{t.chatHeaderDate}</div>

        <div className="assistant-message">
          <span className="message-avatar" aria-hidden="true">
            ✦
          </span>
          <div className="message-bubble">
            <p>{t.assistantGreeting}</p>
            <p className="bubble-sub">{t.assistantPromptNext}</p>
          </div>
        </div>

        {turns.length === 0 && (
          <div className="topic-chips-block">
            <span className="topic-chips-label">{t.quickTopicsLabel}</span>
            <div className="topic-chips">
              {t.quickTopics.map((topic) => (
                <button
                  key={topic.label}
                  type="button"
                  className="topic-chip"
                  onClick={() => handleSelectTopic(topic.starter)}
                >
                  + {topic.label}
                </button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn) =>
          turn.role === 'citizen' ? (
            <div key={turn.id} className="citizen-message">
              <div className="citizen-bubble">
                <p>{turn.content}</p>
              </div>
            </div>
          ) : (
            <div key={turn.id} className="assistant-message">
              <span className="message-avatar" aria-hidden="true">
                ✦
              </span>
              <div className="message-bubble">
                {turn.detectedLanguage && (
                  <span className="ai-lang-tag">{turn.detectedLanguage}</span>
                )}
                <p>{turn.content}</p>
                {turn.requiresClarification && turn.missingFields?.length > 0 && (
                  <div className="ai-missing-row">
                    <span>{t.missingFieldsLabel}</span>
                    {turn.missingFields.map((field) => (
                      <code key={field}>{field}</code>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )
        )}

        {aiLoading && (
          <div className="assistant-message" aria-live="polite">
            <span className="message-avatar" aria-hidden="true">
              ✦
            </span>
            <div className="message-bubble ai-thinking-bubble">
              <span className="ai-loading-dot" aria-hidden="true" />
              {t.chatSending}
            </div>
          </div>
        )}

        {aiError && (
          <div className="alert alert-error ai-chat-alert" role="alert">
            <p className="ai-error-text">{aiError}</p>
            {pendingRetry && (
              <button
                type="button"
                className="ai-retry-btn"
                onClick={handleRetry}
                disabled={aiLoading || submittingRegistration || pendingRetryAt !== null}
              >
                ↻ {t.chatRetryButton}
              </button>
            )}
            {pendingRetryAt !== null && (
              <p role="status">{t.rateLimitRetryWait}</p>
            )}
          </div>
        )}

        {responseReminderVisible && (
          <div className="alert alert-success" role="status">
            {t.missingResponseReminder}
          </div>
        )}

        {showSummaryCard && (
          <div className="ai-summary-card" aria-live="polite">
            <div className="ai-summary-head">
              <strong>{t.summaryCardTitle}</strong>
              <span className="ai-lang-tag">{latestResult.detected_language}</span>
            </div>

            <dl className="ai-summary-grid">
              <div>
                <dt>{t.summaryProblem}</dt>
                <dd>{latestResult.problem || '—'}</dd>
              </div>
              <div>
                <dt>{t.summaryLocation}</dt>
                <dd>{latestResult.location || '—'}</dd>
              </div>
              {latestResult.duration && (
                <div>
                  <dt>{t.summaryDuration}</dt>
                  <dd>{latestResult.duration}</dd>
                </div>
              )}
              <div>
                <dt>{t.summaryCategory}</dt>
                <dd>
                  {latestResult.suggested_category || '—'}
                  <small className="tentative-note">
                    {latestResult.category_status || t.summaryCategoryNote}
                  </small>
                </dd>
              </div>
            </dl>

            <div className="ai-summary-original">
              <span>{t.summaryOriginal}</span>
              <p>{latestResult.original_complaint}</p>
            </div>

            <PriorityImpactFields
              t={t}
              values={priorityFacts}
              onChange={onPriorityFactChange}
              idPrefix="chat-priority"
              disabled={submittingRegistration}
            />

            <DynamicIntakeFields
              t={t}
              schema={fieldSchema}
              values={dynamicAnswers}
              errors={dynamicErrors}
              onChange={handleDynamicAnswerChange}
              disabled={submittingRegistration || aiLoading}
              idPrefix="chat-dynamic"
            />

            {latestResult.is_sensitive && latestResult.sensitivity_notice && (
              <div className="ai-sensitivity-banner">{latestResult.sensitivity_notice}</div>
            )}

            <div className="ai-summary-actions">
              <button
                type="button"
                className="primary-button"
                disabled={submittingRegistration || aiLoading || !latestResult.draft_version}
                onClick={handleConfirmWithAnswers}
              >
                {submittingRegistration ? t.confirmingRegister : t.confirmRegisterButton}
                <span aria-hidden="true">✓</span>
              </button>
              <button
                type="button"
                className="secondary-button"
                disabled={submittingRegistration || aiLoading}
                onClick={handleRequestCorrection}
              >
                {t.requestCorrectionButton}
              </button>
            </div>

            {correctionMode && (
              <p className="ai-correction-hint">{t.correctionPromptHint}</p>
            )}
          </div>
        )}

        {created && (
          <div className="assistant-message assistant-confirm-msg" aria-live="polite">
            <span className="message-avatar" aria-hidden="true">
              ✓
            </span>
            <div className="message-bubble confirm-bubble">
              <p>
                {t.assistantConfirmBubble}{' '}
                <code className="inline-grievance-id">{created.grievance_id}</code>
              </p>
              {created.location && (
                <small>
                  {t.assistantSubmittedBubble} {created.location}
                </small>
              )}
            </div>
          </div>
        )}

        {created && (
          <div className="tracking-credential-card" role="status">
            {created.tracking_credential ? (
              <>
                <strong>{t.trackingCredentialTitle}</strong>
                <p>{t.trackingCredentialWarning}</p>
                <div className="tracking-credential-row">
                  <code>{created.tracking_credential}</code>
                  <button
                    type="button"
                    className="copy-id-btn"
                    onClick={() =>
                      handleCopyCredential(created.tracking_credential)
                    }
                  >
                    {credentialCopied ? t.copiedCredential : t.copyCredential}
                  </button>
                </div>
                {!trackingCredentialStored && (
                  <p className="tracking-storage-warning">
                    {t.trackingCredentialStorageWarning}
                  </p>
                )}
              </>
            ) : (
              <p className="tracking-storage-warning" role="alert">
                {t.trackingCredentialMissing}
              </p>
            )}
          </div>
        )}

        <div className="citizen-hint">{t.prototypeNote}</div>
      </div>

      <form className="chat-composer" onSubmit={handleSendMessage}>
        <input
          ref={inputRef}
          type="text"
          value={chatInput}
          onChange={(event) => setChatInput(event.target.value)}
          placeholder={t.chatInputPlaceholder}
          maxLength={5000}
          disabled={aiLoading || submittingRegistration}
          aria-label={t.chatInputPlaceholder}
        />
        <button
          type="button"
          className={`voice-record-btn${voiceActive ? ' is-recording' : ''}`}
          onClick={handleVoiceInput}
          disabled={!speechRecognitionSupported || aiLoading || submittingRegistration}
          aria-label={voiceActive ? t.voiceStop : t.voiceStart}
          aria-pressed={voiceState === 'listening'}
          title={speechRecognitionSupported ? (voiceActive ? t.voiceStop : t.voiceStart) : t.voiceUnsupported}
        >
          {voiceActive ? (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="7" y="7" width="10" height="10" rx="1.5" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="9" y="3" width="6" height="12" rx="3" />
              <path d="M5 11a7 7 0 0 0 14 0M12 18v3m-4 0h8" />
            </svg>
          )}
        </button>
        <select
          className="voice-language-select"
          value={voiceLanguage}
          onChange={(event) => setVoiceLanguage(event.target.value)}
          disabled={voiceActive || aiLoading || submittingRegistration}
          aria-label={t.voiceLanguageLabel}
          title={t.voiceLanguageLabel}
        >
          {VOICE_LANGUAGES.map((voiceLanguageOption) => (
            <option key={voiceLanguageOption.code} value={voiceLanguageOption.code}>
              {voiceLanguageOption.label}
            </option>
          ))}
        </select>
        <button
          type="submit"
          className="chat-send-btn"
          disabled={aiLoading || submittingRegistration || !chatInput.trim()}
        >
          {aiLoading ? t.chatSending : t.chatSendButton}
        </button>
        {(voiceError || !speechRecognitionSupported || voiceActive) && (
          <div
            className={`voice-feedback${voiceError ? ' is-error' : ''}`}
            role={voiceError ? 'alert' : 'status'}
            aria-live={voiceError ? 'assertive' : 'polite'}
          >
            {voiceState === 'listening' && <span className="voice-recording-dot" aria-hidden="true" />}
            <span>
              {voiceError ||
                (!speechRecognitionSupported
                  ? t.voiceUnsupported
                  : voiceState === 'starting'
                    ? t.voiceStarting
                    : voiceState === 'stopping'
                      ? t.voiceStopping
                      : t.voiceListening)}
            </span>
          </div>
        )}
      </form>

      <div className="assistant-footer">
        <span className="footer-shield" aria-hidden="true">
          ♢
        </span>
        <span>{t.assistantFooter}</span>
      </div>
    </aside>
  )
}
