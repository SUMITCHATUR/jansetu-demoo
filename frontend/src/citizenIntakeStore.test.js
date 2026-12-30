import assert from 'node:assert/strict'
import test from 'node:test'
import {
  canAutomaticallyRetrySubmission,
  createCitizenIntakeStore,
  responseReminderIsDue,
  submissionFailureState,
  submissionRetryAt,
} from './citizenIntakeStore.js'
import {
  confirmGrievanceSubmission,
  retryAfterMilliseconds,
} from './api/grievances.js'

function memoryAdapter() {
  const records = new Map()
  return {
    get: async (id) => records.get(id),
    getAll: async () => [...records.values()],
    put: async (record) => records.set(record.id, record),
    delete: async (id) => records.delete(id),
  }
}

test('a saved citizen draft can be resumed from persistent storage', async () => {
  const store = createCitizenIntakeStore(memoryAdapter())
  const draft = { complaint: 'Water supply has been unavailable for several days.', location: 'Ward 4' }

  await store.saveDraft('manual', draft)

  assert.deepEqual(await store.loadDraft('manual'), draft)
})

test('offline submission failures remain pending for reconnect retry', () => {
  assert.equal(submissionFailureState(new Error('NETWORK_ERROR'), true), 'pending')
  assert.equal(submissionFailureState(new Error('request failed'), false), 'pending')
})

test('a resumed submission retains one stable queue ID across retries', async () => {
  const store = createCitizenIntakeStore(memoryAdapter())
  const queued = {
    id: 'intake-session-1',
    status: 'pending',
    createdAt: 1,
    submission: { complaint_text: 'A saved citizen complaint.' },
  }

  await store.saveSubmission(queued)
  const resumed = (await store.loadSubmissions())[0]
  await store.saveSubmission({ ...resumed, status: 'retrying' })

  const afterRetry = await store.loadSubmissions()
  assert.equal(afterRetry.length, 1)
  assert.equal(afterRetry[0].id, queued.id)
  assert.equal(afterRetry[0].status, 'retrying')
})

test('a submission interrupted by refresh retains its persisted retrying state', async () => {
  const store = createCitizenIntakeStore(memoryAdapter())
  await store.saveSubmission({
    id: 'intake-session-interrupted',
    status: 'retrying',
    createdAt: 1,
    retryAt: 5000,
    submission: { complaint_text: 'A pending submission.' },
  })

  const [restored] = await store.loadSubmissions()

  assert.equal(restored.id, 'intake-session-interrupted')
  assert.equal(restored.status, 'retrying')
  assert.equal(restored.retryAt, 5000)
})

test('rate-limit responses remain retryable and use a conservative fallback delay', () => {
  assert.equal(submissionFailureState({ status: 429 }, true), 'pending')
  assert.equal(submissionRetryAt({ status: 429, retryAfterMs: 5000 }, 1000), 6000)
  assert.equal(submissionRetryAt({ status: 429 }, 1000), 61000)
  assert.equal(submissionRetryAt({ status: 429, retryAfterMs: null }, 1000), 61000)
  assert.equal(submissionRetryAt({ status: 503 }, 1000), null)
})

test('expired confirmations require citizen action instead of automatic retry', () => {
  assert.equal(
    canAutomaticallyRetrySubmission({
      status: 'pending',
      requiresExplicitConfirmation: true,
    }),
    false,
  )
  assert.equal(
    canAutomaticallyRetrySubmission({ status: 'retrying' }),
    true,
  )
})

test('Retry-After accepts both delay-seconds and HTTP-date values', () => {
  const now = Date.parse('Wed, 21 Oct 2015 07:27:00 GMT')
  assert.equal(retryAfterMilliseconds('4', now), 4000)
  assert.equal(
    retryAfterMilliseconds('Wed, 21 Oct 2015 07:27:04 GMT', now),
    4000,
  )
  assert.equal(retryAfterMilliseconds('invalid', now), null)
})

test('429 API errors preserve Retry-After for delayed submission retries', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => ({
    ok: false,
    status: 429,
    headers: { get: (name) => name.toLowerCase() === 'retry-after' ? '7' : null },
    json: async () => ({ detail: 'Too many requests.' }),
  })

  try {
    await assert.rejects(
      confirmGrievanceSubmission({ complaint_text: 'Saved complaint.' }),
      (error) => error.status === 429 && error.retryAfterMs === 7000,
    )
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('expired confirmation state and saved attachments survive reload', async () => {
  const store = createCitizenIntakeStore(memoryAdapter())
  const attachment = { name: 'water-supply.jpg', size: 12 }
  await store.saveSubmission({
    id: 'intake-session-expired',
    status: 'failed',
    createdAt: 1,
    confirmationToken: null,
    requiresExplicitConfirmation: true,
    evidenceFiles: [attachment],
    submission: {
      complaint_text: 'A saved citizen complaint.',
      location: 'Ward 4',
    },
  })

  const [restored] = await store.loadSubmissions()

  assert.equal(restored.requiresExplicitConfirmation, true)
  assert.equal(restored.confirmationToken, null)
  assert.equal(restored.submission.location, 'Ward 4')
  assert.deepEqual(restored.evidenceFiles, [attachment])
})

test('non-network submission failures are exposed as failed', () => {
  assert.equal(submissionFailureState(new Error('Invalid request'), true), 'failed')
})

test('a missing citizen reply triggers a reminder after the waiting period', () => {
  const day = 24 * 60 * 60 * 1000
  assert.equal(responseReminderIsDue(1000, 1000 + day - 1), false)
  assert.equal(responseReminderIsDue(1000, 1000 + day), true)
  assert.equal(responseReminderIsDue(null, 1000 + day), false)
})
