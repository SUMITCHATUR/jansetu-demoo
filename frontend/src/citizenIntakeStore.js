const DATABASE_NAME = 'jansetu-citizen-intake'
const STORE_NAME = 'records'
const DATABASE_VERSION = 1

function openDatabase() {
  if (typeof indexedDB === 'undefined') {
    return Promise.reject(new Error('Persistent citizen storage is unavailable.'))
  }

  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION)
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE_NAME)) {
        request.result.createObjectStore(STORE_NAME, { keyPath: 'id' })
      }
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error || new Error('Unable to open citizen storage.'))
    request.onblocked = () => reject(new Error('Citizen storage is blocked by another browser tab.'))
  })
}

async function withObjectStore(mode, callback) {
  const database = await openDatabase()
  try {
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction(STORE_NAME, mode)
      const store = transaction.objectStore(STORE_NAME)
      let request
      try {
        request = callback(store)
      } catch (error) {
        reject(error)
        return
      }
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error || new Error('Citizen storage request failed.'))
      transaction.onabort = () => reject(transaction.error || new Error('Citizen storage transaction failed.'))
    })
  } finally {
    database.close()
  }
}

const indexedDbAdapter = {
  get: (id) => withObjectStore('readonly', (store) => store.get(id)),
  getAll: () => withObjectStore('readonly', (store) => store.getAll()),
  put: (record) => withObjectStore('readwrite', (store) => store.put(record)),
  delete: (id) => withObjectStore('readwrite', (store) => store.delete(id)),
}

export function createCitizenIntakeStore(adapter = indexedDbAdapter) {
  return {
    async saveDraft(key, draft) {
      await adapter.put({ id: `draft:${key}`, type: 'draft', updatedAt: Date.now(), draft })
    },
    async loadDraft(key) {
      const record = await adapter.get(`draft:${key}`)
      return record?.draft || null
    },
    async removeDraft(key) {
      await adapter.delete(`draft:${key}`)
    },
    async saveSubmission(submission) {
      await adapter.put({
        ...submission,
        id: `submission:${submission.id}`,
        type: 'submission',
        updatedAt: Date.now(),
      })
    },
    async loadSubmissions() {
      const records = await adapter.getAll()
      return records
        .filter((record) => record.type === 'submission')
        .map(({ id, ...submission }) => ({
          ...submission,
          id: id.slice('submission:'.length),
        }))
        .sort((left, right) => left.createdAt - right.createdAt)
    },
  }
}

export const citizenIntakeStore = createCitizenIntakeStore()

export function submissionFailureState(error, isOnline) {
  if (
    error?.status === 429 ||
    !isOnline ||
    error?.message === 'NETWORK_ERROR' ||
    error?.message === 'TIMEOUT_ERROR'
  ) {
    return 'pending'
  }
  return 'failed'
}

export function canAutomaticallyRetrySubmission(record) {
  return (
    !record.requiresExplicitConfirmation &&
    (record.status === 'pending' || record.status === 'retrying')
  )
}

export function submissionRetryAt(error, now = Date.now()) {
  if (error?.status !== 429) return null
  const retryAfterMs =
    error.retryAfterMs === null || error.retryAfterMs === undefined
      ? Number.NaN
      : Number(error.retryAfterMs)
  const delayMs = Number.isFinite(retryAfterMs) && retryAfterMs >= 0
    ? Math.max(1000, retryAfterMs)
    : 60 * 1000
  return now + delayMs
}

export function responseReminderIsDue(requestedAt, now = Date.now()) {
  if (requestedAt === null || requestedAt === undefined || requestedAt === '') {
    return false
  }
  const timestamp = Number(requestedAt)
  return Number.isFinite(timestamp) && now - timestamp >= 24 * 60 * 60 * 1000
}
