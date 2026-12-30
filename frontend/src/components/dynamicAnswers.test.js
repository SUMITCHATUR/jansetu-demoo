import assert from 'node:assert/strict'
import test from 'node:test'
import { validateDynamicAnswersLocally } from './dynamicAnswers.js'

const V4_C001_SCHEMA = {
  active_policy: true,
  policy_version: 'V4',
  category_id: 'C001',
  fields: [
    { field_id: 'landmark', label: 'Nearest public landmark', type: 'text', required: true, constraint: {} },
    { field_id: 'access_blocked', label: 'Is access blocked?', type: 'boolean', required: true, constraint: {} },
    {
      field_id: 'days_seen',
      label: 'How many days has it persisted?',
      type: 'integer',
      required: true,
      constraint: { min: 1, max: 365 },
    },
    {
      field_id: 'impact',
      label: 'How widespread is the issue?',
      type: 'enum',
      required: true,
      constraint: { options: ['single', 'street', 'area', 'district'] },
    },
  ],
}

test('all four field types validate when complete', () => {
  const errors = validateDynamicAnswersLocally(V4_C001_SCHEMA, {
    landmark: 'Clock tower',
    access_blocked: true,
    days_seen: '12',
    impact: 'street',
  })
  assert.deepEqual(errors, [])
})

test('missing required answers are reported per field', () => {
  const errors = validateDynamicAnswersLocally(V4_C001_SCHEMA, {
    landmark: 'Clock tower',
  })
  const codes = Object.fromEntries(errors.map((e) => [e.field, e.code]))
  assert.equal(codes.access_blocked, 'MISSING_REQUIRED')
  assert.equal(codes.days_seen, 'MISSING_REQUIRED')
  assert.equal(codes.impact, 'MISSING_REQUIRED')
  assert.equal(codes.landmark, undefined)
})

test('integer constraints enforce min and max', () => {
  const base = { landmark: 'X', access_blocked: true, impact: 'area' }
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, days_seen: '0' })[0].code,
    'BELOW_MINIMUM'
  )
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, days_seen: '366' })[0].code,
    'ABOVE_MAXIMUM'
  )
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, days_seen: '1.5' })[0].code,
    'INVALID_INTEGER'
  )
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, days_seen: 'abc' })[0].code,
    'INVALID_INTEGER'
  )
})

test('boolean must be a real boolean', () => {
  const base = { landmark: 'X', days_seen: '3', impact: 'area' }
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, access_blocked: 'yes' })[0].code,
    'INVALID_BOOLEAN'
  )
  assert.deepEqual(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, access_blocked: false }),
    []
  )
})

test('enum must match a defined option', () => {
  const base = { landmark: 'X', access_blocked: true, days_seen: '3' }
  assert.equal(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, impact: 'whole_city' })[0].code,
    'INVALID_OPTION'
  )
  assert.deepEqual(
    validateDynamicAnswersLocally(V4_C001_SCHEMA, { ...base, impact: 'district' }),
    []
  )
})

test('empty or whitespace text is rejected', () => {
  const errors = validateDynamicAnswersLocally(V4_C001_SCHEMA, {
    landmark: '   ',
    access_blocked: true,
    days_seen: '3',
    impact: 'area',
  })
  assert.equal(errors[0].field, 'landmark')
  assert.equal(errors[0].code, 'EMPTY_VALUE')
})

test('inactive or empty schema produces no errors', () => {
  assert.deepEqual(validateDynamicAnswersLocally(null, {}), [])
  assert.deepEqual(validateDynamicAnswersLocally({ active_policy: false, fields: [] }, {}), [])
  assert.deepEqual(validateDynamicAnswersLocally({ active_policy: true, fields: [] }, {}), [])
})
