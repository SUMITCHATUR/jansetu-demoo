import { formatDate, statusText } from '../i18n/translations'
import { SupplementaryAnswers } from './SupplementaryAnswers'
import { BASE_STAGES, getStageProgress } from './trackingProgress'

export function TrackingPanel({
  t,
  language,
  grievanceId,
  trackingCredential,
  onTrackingCredentialChange,
  onGrievanceIdChange,
  onTrackSubmit,
  onRefresh,
  tracking,
  trackingLoading,
  error,
  recentIds,
  onSelectRecentId,
  reopenReason,
  onReopenReasonChange,
  onReopenSubmit,
  reopenLoading,
  reopenError,
  reopenSuccess,
}) {
  const { completedStages, currentStage, isBranchStatus } = getStageProgress(
    tracking?.current_status,
    tracking?.timeline
  )
  const canReopen =
    tracking?.current_status === 'Resolved' && Boolean(trackingCredential)

  return (
    <div className="tracking-panel">
      <div className="tracking-intro">
        <div className="tracking-icon" aria-hidden="true">
          ◎
        </div>
        <div>
          <span className="form-kicker">{t.trackKicker}</span>
          <h3>{t.trackHeading}</h3>
          <p>{t.trackSubtitle}</p>
        </div>
      </div>

      <form className="tracking-form" onSubmit={onTrackSubmit}>
        <label htmlFor="grievance-id">{t.grievanceId}</label>
        <div className="tracking-input-row">
          <input
            id="grievance-id"
            value={grievanceId}
            onChange={(event) => onGrievanceIdChange(event.target.value.toUpperCase())}
            placeholder={t.grievancePlaceholder}
            autoComplete="off"
          />
          <button className="primary-button" type="submit" disabled={trackingLoading}>
            {trackingLoading ? t.searching : t.searchButton}
            <span aria-hidden="true">⌕</span>
          </button>
        </div>
        <label htmlFor="tracking-credential">{t.trackingCredentialLabel}</label>
        <input
          id="tracking-credential"
          type="password"
          autoComplete="off"
          value={trackingCredential}
          onChange={(event) => onTrackingCredentialChange(event.target.value)}
          placeholder={t.trackingCredentialPlaceholder}
        />
        <p className="field-hint">{t.trackingCredentialHelp}</p>

        {recentIds.length > 0 && (
          <div className="recent-ids-row">
            <span>{t.recentIdsLabel}</span>
            <div className="recent-ids-list">
              {recentIds.map((id) => (
                <button
                  key={id}
                  type="button"
                  className="recent-id-chip"
                  onClick={() => onSelectRecentId(id)}
                  disabled={trackingLoading}
                >
                  {id}
                </button>
              ))}
            </div>
          </div>
        )}

        {error && (
          <div className="alert alert-error" role="alert">
            {error}
          </div>
        )}
      </form>

      {tracking && (
        <div className="tracking-result">
          <div className="tracking-result-head">
            <div>
              <span className="form-kicker">{t.recordKicker}</span>
              <h3>{tracking.grievance_id}</h3>
            </div>
            <div className="tracking-head-actions">
              <span
                className={`status-pill ${String(tracking.current_status)
                  .toLowerCase()
                  .replaceAll(' ', '-')}`}
              >
                {statusText(tracking.current_status, t)}
              </span>
              <button
                type="button"
                className="secondary-button"
                onClick={onRefresh}
                disabled={trackingLoading}
              >
                {trackingLoading ? t.refreshing : t.refreshButton}
              </button>
            </div>
          </div>

          <div className="tracking-facts">
            <div>
              <span>{t.currentStatus}</span>
              <strong>{statusText(tracking.current_status, t)}</strong>
            </div>
            <div>
              <span>{t.submittedOn}</span>
              <strong>{formatDate(tracking.created_at, language)}</strong>
            </div>
          </div>

          <div className="stage-progress-block">
            <div className="timeline-heading">
              <h4>{t.stageProgress}</h4>
              {isBranchStatus && (
                <span className="branch-status-tag">
                  {statusText(tracking.current_status, t)}
                </span>
              )}
            </div>
            <ol className="stage-stepper" aria-label={t.stageProgress}>
              {BASE_STAGES.map((stage, index) => {
                const isCompleted = completedStages.has(stage)
                const isCurrent = currentStage === stage
                const stateClass = isCompleted
                  ? 'completed'
                  : isCurrent
                    ? 'current'
                    : 'upcoming'
                return (
                  <li key={stage} className={`stage-step ${stateClass}`}>
                    <span className="stage-dot">{isCompleted ? '✓' : index + 1}</span>
                    <span className="stage-label">{statusText(stage, t)}</span>
                  </li>
                )
              })}
            </ol>
          </div>

          <div className="timeline-heading">
            <h4>{t.timeline}</h4>
            <span>
              {tracking.timeline?.length || 0} {t.updatesCount}
            </span>
          </div>

          {tracking.timeline?.length ? (
            <ol className="timeline-list">
              {tracking.timeline.map((item, index) => (
                <li
                  className="timeline-item"
                  key={`${item.new_status}-${item.changed_at}-${index}`}
                >
                  <span
                    className={`timeline-marker ${
                      index === tracking.timeline.length - 1 ? 'latest' : ''
                    }`}
                  >
                    {index === tracking.timeline.length - 1 ? '●' : '✓'}
                  </span>
                  <div className="timeline-body">
                    <div className="timeline-title-row">
                      <strong>{statusText(item.new_status, t)}</strong>
                      <time>{formatDate(item.changed_at, language)}</time>
                    </div>
                  </div>
                </li>
              ))}
            </ol>
          ) : (
            <p className="empty-timeline">{t.noTimeline}</p>
          )}

          <SupplementaryAnswers
            t={t}
            grievanceId={tracking.grievance_id}
            trackingCredential={trackingCredential}
          />

          <div className="reopen-section">
            {canReopen ? (
              <form className="reopen-form" onSubmit={onReopenSubmit}>
                <div className="reopen-header">
                  <h4>{t.reopenTitle}</h4>
                  <p>{t.reopenDescription}</p>
                </div>
                <label htmlFor="reopen-reason">
                  {t.reopenReasonLabel}
                  <span className="required">*</span>
                </label>
                <textarea
                  id="reopen-reason"
                  rows="3"
                  maxLength="1000"
                  value={reopenReason}
                  onChange={(event) => onReopenReasonChange(event.target.value)}
                  placeholder={t.reopenReasonPlaceholder}
                />
                <div className="field-meta">
                  <span>Min 5 characters</span>
                  <span>{reopenReason.length}/1000</span>
                </div>

                {reopenError && (
                  <div className="alert alert-error" role="alert">
                    {reopenError}
                  </div>
                )}
                {reopenSuccess && (
                  <div className="alert alert-success" role="status">
                    {reopenSuccess}
                  </div>
                )}

                <div className="form-actions">
                  <button
                    className="reopen-button"
                    type="submit"
                    disabled={reopenLoading}
                  >
                    {reopenLoading ? t.reopening : t.reopenButton}
                    <span aria-hidden="true">↺</span>
                  </button>
                </div>
              </form>
            ) : (
              <div className="reopen-info-box">
                <strong>{t.reopenUnavailableTitle}</strong>
                <p>
                  {tracking?.current_status === 'Resolved' && !trackingCredential
                    ? t.trackingCredentialRequired
                    : t.reopenUnavailableHint}
                </p>
                {reopenSuccess && (
                  <div className="alert alert-success" role="status">
                    {reopenSuccess}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
