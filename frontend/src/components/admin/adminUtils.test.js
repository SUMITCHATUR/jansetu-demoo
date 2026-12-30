import assert from 'node:assert/strict'
import test from 'node:test'
import {
  resolveIncidentPrimaryId,
  validatePrimaryAssignment,
} from './adminUtils.js'

const group = {
  group_id: 'INC-47AB131C',
  primary: { primary_grievance_id: 'GRV-A1BD6F1C' },
}

test('persisted primary wins over a diverged unsaved dropdown selection', () => {
  assert.equal(
    resolveIncidentPrimaryId(group, 'GRV-94F38AEA'),
    'GRV-A1BD6F1C'
  )
})

test('persisted primary is used when dropdown matches it', () => {
  assert.equal(
    resolveIncidentPrimaryId(group, 'GRV-A1BD6F1C'),
    'GRV-A1BD6F1C'
  )
})

test('unsaved dropdown selection is used only when nothing is persisted', () => {
  const unsaved = { group_id: 'INC-47AB131C', primary: null }
  assert.equal(
    resolveIncidentPrimaryId(unsaved, 'GRV-94F38AEA'),
    'GRV-94F38AEA'
  )
})

test('returns null when no primary exists anywhere', () => {
  assert.equal(resolveIncidentPrimaryId({ group_id: 'INC-X', primary: null }), null)
  assert.equal(resolveIncidentPrimaryId(undefined, undefined), null)
})

test('assignment validation blocks when no primary is persisted', () => {
  assert.equal(
    validatePrimaryAssignment({ persistedPrimaryId: null, reason: '' }),
    'Select and save a primary complaint before assignment.'
  )
  assert.equal(
    validatePrimaryAssignment({ persistedPrimaryId: null, reason: 'valid reason' }),
    'Select and save a primary complaint before assignment.'
  )
  assert.equal(
    validatePrimaryAssignment({ persistedPrimaryId: undefined, reason: 'valid reason' }),
    'Select and save a primary complaint before assignment.'
  )
})

test('assignment validation blocks empty or short reasons', () => {
  for (const reason of [undefined, null, '', '    ', 'abcd', 'abc ']) {
    assert.equal(
      validatePrimaryAssignment({ persistedPrimaryId: 'GRV-A1BD6F1C', reason }),
      'Enter a review reason before executing the assignment.'
    )
  }
})

test('assignment validation reports missing primary before an invalid reason', () => {
  assert.equal(
    validatePrimaryAssignment({ persistedPrimaryId: null, reason: 'ab' }),
    'Select and save a primary complaint before assignment.'
  )
})

test('unsaved dropdown selection alone cannot satisfy assignment validation', () => {
  const unsavedGroup = { group_id: 'INC-47AB131C', primary: null }
  // resolveIncidentPrimaryId still resolves the dropdown fallback for display,
  // but validation requires the persisted primary specifically.
  assert.equal(
    resolveIncidentPrimaryId(unsavedGroup, 'GRV-94F38AEA'),
    'GRV-94F38AEA'
  )
  assert.equal(
    validatePrimaryAssignment({
      persistedPrimaryId: unsavedGroup.primary?.primary_grievance_id || null,
      reason: 'Reviewed incident group and confirmed routing.',
    }),
    'Select and save a primary complaint before assignment.'
  )
})

test('assignment validation passes for a persisted primary with a valid reason', () => {
  assert.equal(
    validatePrimaryAssignment({
      persistedPrimaryId: resolveIncidentPrimaryId(group, 'GRV-94F38AEA'),
      reason: 'Reviewed incident group and confirmed routing.',
    }),
    null
  )
})
