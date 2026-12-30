/**
 * Dynamically renders the citizen intake questions defined by the active
 * versioned policy snapshot. Field labels/prompts come from the snapshot's
 * fields.csv (data, not hardcoded); only the surrounding UI chrome is
 * localized through the existing translation object.
 */

function fieldConstraint(field) {
  return field.constraint || {}
}

function fieldErrorFor(errors, fieldId) {
  return (errors || []).find((item) => item.field === fieldId) || null
}

function DynamicField({
  t,
  field,
  value,
  onChange,
  error,
  disabled,
  idPrefix,
}) {
  const id = `${idPrefix}-${field.field_id}`
  const constraint = fieldConstraint(field)
  const errorId = `${id}-error`
  const describedBy = error ? errorId : undefined

  let control
  if (field.type === 'integer') {
    control = (
      <input
        id={id}
        type="number"
        inputMode="numeric"
        value={value ?? ''}
        min={constraint.min ?? undefined}
        max={constraint.max ?? undefined}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy}
        onChange={(event) => onChange(field.field_id, event.target.value)}
      />
    )
  } else if (field.type === 'boolean') {
    control = (
      <select
        id={id}
        value={value === undefined || value === null ? '' : String(value)}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy}
        onChange={(event) => {
          const next = event.target.value
          onChange(field.field_id, next === '' ? undefined : next === 'true')
        }}
      >
        <option value="">{t.dynamicAnswerUnset}</option>
        <option value="true">{t.dynamicAnswerYes}</option>
        <option value="false">{t.dynamicAnswerNo}</option>
      </select>
    )
  } else if (field.type === 'enum') {
    control = (
      <select
        id={id}
        value={value ?? ''}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy}
        onChange={(event) => onChange(field.field_id, event.target.value)}
      >
        <option value="">{t.dynamicAnswerUnset}</option>
        {(constraint.options || []).map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    )
  } else {
    control = (
      <input
        id={id}
        type="text"
        value={value ?? ''}
        maxLength={500}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy}
        onChange={(event) => onChange(field.field_id, event.target.value)}
      />
    )
  }

  return (
    <div className="dynamic-intake-field">
      <label htmlFor={id}>
        {field.label}
        {field.required ? <span className="required-marker"> *</span> : null}
      </label>
      {control}
      {error && (
        <p className="dynamic-field-error" id={errorId} role="alert">
          {error.message || t.dynamicAnswerInvalid}
        </p>
      )}
    </div>
  )
}

export function DynamicIntakeFields({
  t,
  schema,
  values,
  onChange,
  errors = [],
  disabled = false,
  idPrefix = 'dynamic-field',
}) {
  const fields = schema?.fields || []
  if (!schema?.active_policy || fields.length === 0) {
    return null
  }
  return (
    <fieldset className="dynamic-intake-fields" disabled={disabled}>
      <legend>{t.dynamicFieldsTitle}</legend>
      {schema.evidence_mode && (
        <p className="dynamic-fields-note">
          {t.dynamicEvidenceNote.replace('{mode}', schema.evidence_mode)}
        </p>
      )}
      {fields.map((field) => (
        <DynamicField
          key={field.field_id}
          t={t}
          field={field}
          value={values[field.field_id]}
          error={fieldErrorFor(errors, field.field_id)}
          disabled={disabled}
          idPrefix={idPrefix}
          onChange={onChange}
        />
      ))}
    </fieldset>
  )
}
