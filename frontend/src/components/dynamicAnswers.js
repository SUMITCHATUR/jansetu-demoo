/**
 * Client-side pre-check mirroring the backend rules closely enough to give
 * immediate feedback. The server remains the authoritative validator.
 */
export function validateDynamicAnswersLocally(schema, values) {
  const errors = []
  const fields = schema?.fields || []
  for (const field of fields) {
    const raw = values?.[field.field_id]
    const missing = raw === undefined || raw === null
    if (field.required && missing) {
      errors.push({ field: field.field_id, code: 'MISSING_REQUIRED', message: '' })
      continue
    }
    if (missing) continue
    const constraint = field.constraint || {}
    if (field.type === 'integer') {
      const text = String(raw).trim()
      if (!/^[+-]?\d+$/.test(text)) {
        errors.push({ field: field.field_id, code: 'INVALID_INTEGER', message: '' })
        continue
      }
      const num = Number(text)
      if (constraint.min !== undefined && constraint.min !== null && num < constraint.min) {
        errors.push({ field: field.field_id, code: 'BELOW_MINIMUM', message: '' })
      } else if (constraint.max !== undefined && constraint.max !== null && num > constraint.max) {
        errors.push({ field: field.field_id, code: 'ABOVE_MAXIMUM', message: '' })
      }
    } else if (field.type === 'boolean') {
      if (typeof raw !== 'boolean') {
        errors.push({ field: field.field_id, code: 'INVALID_BOOLEAN', message: '' })
      }
    } else if (field.type === 'enum') {
      if (!(constraint.options || []).includes(raw)) {
        errors.push({ field: field.field_id, code: 'INVALID_OPTION', message: '' })
      }
    } else if (field.type === 'text') {
      if (typeof raw !== 'string' || !raw.trim()) {
        errors.push({ field: field.field_id, code: 'EMPTY_VALUE', message: '' })
      }
    }
  }
  return errors
}
