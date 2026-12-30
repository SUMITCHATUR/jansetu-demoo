import { useEffect, useRef, useState } from 'react'
import { MAX_EVIDENCE_COUNT, removeEvidenceAt, validateEvidenceSelection } from './evidenceValidation'

export function EvidenceUploadField({ t, files, onFilesChange, disabled = false }) {
  const [error, setError] = useState('')
  const previousFiles = useRef(files)

  useEffect(() => {
    const currentFiles = new Set(files)
    previousFiles.current.forEach((item) => {
      if (!currentFiles.has(item)) URL.revokeObjectURL(item.previewUrl)
    })
    previousFiles.current = files
  }, [files])

  useEffect(
    () => () => previousFiles.current.forEach((item) => URL.revokeObjectURL(item.previewUrl)),
    []
  )

  function handleSelection(event) {
    const selected = Array.from(event.currentTarget.files || [])
    const validationError = validateEvidenceSelection(selected, files.length)
    if (validationError) {
      setError(t[validationError])
    } else {
      onFilesChange([
        ...files,
        ...selected.map((file) => ({ file, previewUrl: URL.createObjectURL(file) })),
      ])
      setError('')
    }
    event.currentTarget.value = ''
  }

  return (
    <div className="evidence-upload-field">
      <div className="evidence-upload-heading">
        <label htmlFor="evidence-photo-upload">{t.evidenceTitle}</label>
        <span>{files.length}/3</span>
      </div>
      <p className="field-hint">{t.evidenceInstructions}</p>
      <p className="evidence-privacy-hint">{t.evidencePrivacyHint}</p>
      <input
        id="evidence-photo-upload"
        className="evidence-file-input"
        type="file"
        accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
        multiple
        disabled={disabled || files.length >= MAX_EVIDENCE_COUNT}
        onChange={handleSelection}
        aria-describedby="evidence-upload-help"
        aria-label={t.evidenceTitle}
      />
      <span className="sr-only" id="evidence-upload-help">
        {t.evidenceInstructions}
      </span>
      {error && (
        <p className="evidence-upload-error" role="alert">
          {error}
        </p>
      )}
      {files.length > 0 && (
        <div className="evidence-preview-grid">
          {files.map((preview, index) => (
            <figure className="evidence-preview" key={`${preview.file.name}-${index}`}>
              <img src={preview.previewUrl} alt={`${t.evidencePhotoAlt} ${index + 1}`} />
              <figcaption>{t.evidencePhoto} {index + 1}</figcaption>
              <button
                type="button"
                className="evidence-remove-button"
                onClick={() => {
                  onFilesChange(removeEvidenceAt(files, index))
                  setError('')
                }}
                disabled={disabled}
                aria-label={`${t.evidenceRemove} ${index + 1}`}
                title={t.evidenceRemove}
              >
                {t.evidenceRemove}
              </button>
            </figure>
          ))}
        </div>
      )}
    </div>
  )
}
