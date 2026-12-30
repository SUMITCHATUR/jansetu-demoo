import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveIntakeDispatch } from './intakeRequest.js'

const priorTurns = [
  { id: 'u-1', role: 'citizen', content: 'pani puravatha band aahe' },
  { id: 'a-1', role: 'assistant', content: 'Irregular water supply?' },
]

test('message after a completed registration starts a fresh intake session', () => {
  const plan = resolveIntakeDispatch({
    turns: priorTurns,
    sessionId: 'INTAKE-CONSUMED',
    created: { grievance_id: 'GRV-81F5C646' },
  })
  assert.equal(plan.startNewComplaint, true)
  assert.equal(plan.sessionId, null)
  assert.deepEqual(plan.conversationHistory, [])
  assert.deepEqual(plan.nextTurns, [])
})

test('message during an active intake keeps session and history', () => {
  const plan = resolveIntakeDispatch({
    turns: priorTurns,
    sessionId: 'INTAKE-ACTIVE',
    created: null,
  })
  assert.equal(plan.startNewComplaint, false)
  assert.equal(plan.sessionId, 'INTAKE-ACTIVE')
  assert.deepEqual(plan.conversationHistory, [
    { role: 'citizen', content: 'pani puravatha band aahe' },
    { role: 'assistant', content: 'Irregular water supply?' },
  ])
  assert.deepEqual(plan.nextTurns, priorTurns)
})

test('registration result object of any shape still triggers a fresh session', () => {
  const plan = resolveIntakeDispatch({
    turns: priorTurns,
    sessionId: 'INTAKE-CONSUMED',
    created: { grievance_id: 'GRV-2EA9A744' },
  })
  assert.equal(plan.startNewComplaint, true)
  assert.equal(plan.sessionId, null)
})

test('empty state defaults to a fresh session with empty history', () => {
  const plan = resolveIntakeDispatch()
  assert.equal(plan.startNewComplaint, false)
  assert.equal(plan.sessionId, null)
  assert.deepEqual(plan.conversationHistory, [])
  assert.deepEqual(plan.nextTurns, [])
})
