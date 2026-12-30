import assert from 'node:assert/strict'
import test from 'node:test'
import { getStageProgress } from './trackingProgress.js'

test('Under Review before department assignment marks only Registered completed', () => {
  const result = getStageProgress('Under Review', [
    { old_status: null, new_status: 'Registered' },
    { old_status: 'Registered', new_status: 'Under Review' },
  ])
  assert.equal(result.isBranchStatus, true)
  assert.equal(result.currentStage, null)
  assert.deepEqual([...result.completedStages], ['Registered'])
})

test('Under Review after Assigned marks Registered and Assigned completed', () => {
  const result = getStageProgress('Under Review', [
    { old_status: null, new_status: 'Registered' },
    { old_status: 'Registered', new_status: 'Assigned' },
    { old_status: 'Assigned', new_status: 'Under Review' },
  ])
  assert.equal(result.isBranchStatus, true)
  assert.equal(result.currentStage, null)
  assert.deepEqual([...result.completedStages], ['Registered', 'Assigned'])
})

test('Assigned marks Registered completed and Assigned current', () => {
  const result = getStageProgress('Assigned')
  assert.equal(result.isBranchStatus, false)
  assert.equal(result.currentStage, 'Assigned')
  assert.deepEqual([...result.completedStages], ['Registered'])
})

test('Resolved marks all four stages completed', () => {
  const result = getStageProgress('Resolved')
  assert.equal(result.isBranchStatus, false)
  assert.equal(result.currentStage, null)
  assert.deepEqual([...result.completedStages], [
    'Registered',
    'Assigned',
    'In Progress',
    'Resolved',
  ])
})

test('Reopened does not leave Resolved marked completed', () => {
  const result = getStageProgress('Reopened', [
    { old_status: null, new_status: 'Registered' },
    { old_status: 'Registered', new_status: 'Assigned' },
    { old_status: 'Assigned', new_status: 'In Progress' },
    { old_status: 'In Progress', new_status: 'Resolved' },
    { old_status: 'Resolved', new_status: 'Reopened' },
  ])
  assert.equal(result.isBranchStatus, true)
  assert.equal(result.currentStage, null)
  assert.equal(result.completedStages.has('Resolved'), false)
  assert.deepEqual([...result.completedStages], ['Registered', 'Assigned', 'In Progress'])
})
