import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import {
  getAllGrievances,
  getGrievanceDuplicateRelationships,
  getGrievanceSla,
  createGrievance,
  getTrackingCredentialReissueAvailability,
  loginStaff,
  reissueTrackingCredential,
  reopenGrievance,
  trackGrievance,
} from './grievances.js'
import {
  clearStaffSession,
  getAccessToken,
  saveAccessToken,
} from './authSession.js'
import {
  getTrackingCredential,
  saveTrackingCredential,
} from './citizenTracking.js'
import {
  canViewDashboardSection,
  getDashboardSections,
  isStaffRole,
} from '../auth/roles.js'

const storage = new Map()
const dispatchedEvents = []

globalThis.window = {
  sessionStorage: {
    getItem(key) {
      return storage.has(key) ? storage.get(key) : null
    },
    setItem(key, value) {
      storage.set(key, String(value))
    },
    removeItem(key) {
      storage.delete(key)
    },
  },
  dispatchEvent(event) {
    dispatchedEvents.push(event.type)
  },
}

function response(status, payload) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return payload
    },
  }
}

beforeEach(() => {
  storage.clear()
  dispatchedEvents.length = 0
})

test('staff login verifies the database-backed identity and stores only the access token', async () => {
  const requests = []
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options })
    return requests.length === 1
      ? response(200, { access_token: 'test-access-token' })
      : response(200, {
          id: 8,
          username: 'admin.user',
          role: 'ADMIN',
          department_id: null,
        })
  }

  const user = await loginStaff('admin.user', 'not-a-real-password')

  assert.equal(user.role, 'ADMIN')
  assert.equal(requests[0].url.endsWith('/auth/login'), true)
  assert.equal(requests[0].options.headers.Authorization, undefined)
  assert.deepEqual(JSON.parse(requests[0].options.body), {
    username: 'admin.user',
    password: 'not-a-real-password',
  })
  assert.equal(requests[1].options.headers.Authorization, 'Bearer test-access-token')
  assert.equal(getAccessToken(), 'test-access-token')
  assert.equal(JSON.stringify([...storage.values()]).includes('not-a-real-password'), false)
})

test('invalid login uses a generic authentication error and does not retain a token', async () => {
  globalThis.fetch = async () => response(401, { detail: 'Authentication failed' })

  await assert.rejects(loginStaff('unknown', 'incorrect'), (error) => {
    assert.equal(error.code, 'AUTH_INVALID_CREDENTIALS')
    assert.equal(error.message, 'Invalid username or password.')
    return true
  })
  assert.equal(getAccessToken(), null)
})

test('private requests use bearer auth and a 401 clears the session', async () => {
  saveAccessToken('expired-access-token')
  let authorization
  globalThis.fetch = async (_url, options) => {
    authorization = options.headers.Authorization
    return response(401, { detail: 'Expired' })
  }

  await assert.rejects(getAllGrievances(), (error) => {
    assert.equal(error.code, 'AUTH_SESSION_EXPIRED')
    return true
  })
  assert.equal(authorization, 'Bearer expired-access-token')
  assert.equal(getAccessToken(), null)
  assert.ok(dispatchedEvents.includes('jansetu:staff-session-expired'))
})

test('a 403 reports authorization denial without exposing backend detail', async () => {
  saveAccessToken('staff-access-token')
  globalThis.fetch = async () => response(403, { detail: 'Sensitive internal authorization detail' })

  await assert.rejects(getAllGrievances(), (error) => {
    assert.equal(error.code, 'AUTH_FORBIDDEN')
    assert.equal(error.message, 'Your account does not have permission to perform this action.')
    return true
  })
})

test('public tracking and reopening omit staff bearer tokens and send citizen credentials only in headers', async () => {
  saveAccessToken('staff-access-token')
  const requests = []
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options })
    return response(200, {
      grievance_id: 'GRV-1',
      current_status: 'Resolved',
      created_at: '2026-01-01T00:00:00Z',
      timeline: [],
    })
  }

  await trackGrievance('GRV-1', 'citizen-test-credential')
  await reopenGrievance('GRV-1', 'The issue remains unresolved.', 'citizen-test-credential')

  for (const { options } of requests) {
    assert.equal(options.headers.Authorization, undefined)
    assert.equal(
      options.headers['X-Citizen-Tracking-Credential'],
      'citizen-test-credential'
    )
  }
  assert.equal(requests[0].url.includes('citizen-test-credential'), false)
  assert.equal(requests[1].url.includes('citizen-test-credential'), false)
})

test('citizen tracking response excludes fields outside the minimal API contract', async () => {
  globalThis.fetch = async () => response(200, {
    grievance_id: 'GRV-PRIVATE-1',
    current_status: 'Under Review',
    created_at: '2026-01-01T00:00:00Z',
    timeline: [{
      old_status: null,
      new_status: 'Registered',
      changed_at: '2026-01-01T00:00:00Z',
      note: 'Private internal note',
    }],
    complaint_text: 'Private complaint narrative',
    location: 'Private location',
    evidence: [{ id: 'private-evidence' }],
  })

  const tracked = await trackGrievance('GRV-PRIVATE-1', 'test-credential')

  assert.deepEqual(tracked, {
    grievance_id: 'GRV-PRIVATE-1',
    current_status: 'Under Review',
    created_at: '2026-01-01T00:00:00Z',
    timeline: [{
      old_status: null,
      new_status: 'Registered',
      changed_at: '2026-01-01T00:00:00Z',
    }],
  })
})

test('legacy tracking requests do not invent or substitute a citizen credential', async () => {
  let captured
  globalThis.fetch = async (_url, options) => {
    captured = options
    return response(404, { detail: 'Tracking authorization failed.' })
  }

  await assert.rejects(trackGrievance('GRV-legacy'))
  assert.equal(captured.headers['X-Citizen-Tracking-Credential'], undefined)
  assert.equal(captured.headers.Authorization, undefined)
})

test('public registration preserves confirmation and omits the staff bearer token', async () => {
  saveAccessToken('staff-access-token')
  let captured
  globalThis.fetch = async (url, options) => {
    captured = { url, options }
    return response(201, {
      grievance_id: 'GRV-2',
      tracking_credential: 'one-time-test-credential',
    })
  }

  const result = await createGrievance(
    {
      complaint_text: 'A sufficiently detailed complaint.',
      location: 'Ward 4',
      confirmation_token: 'one-use-confirmation',
    },
    {}
  )

  assert.equal(result.tracking_credential, 'one-time-test-credential')
  assert.equal(captured.options.headers.Authorization, undefined)
  assert.equal(captured.options.headers['X-Intake-Confirmation'], 'one-use-confirmation')
  assert.equal(captured.options.body.includes('one-use-confirmation'), false)
  assert.equal(captured.url.includes('one-time-test-credential'), false)
})

test('registration forwards policy_evidence_text so confirm/register payloads match', async () => {
  let captured
  globalThis.fetch = async (url, options) => {
    captured = { url, options }
    return response(201, {
      grievance_id: 'GRV-3',
      tracking_credential: 'credential-3',
    })
  }

  await createGrievance(
    {
      complaint_text: 'A sufficiently detailed complaint.',
      location: 'Ward 4, Nanded',
      suggested_category: 'Blocked drainage',
      policy_evidence_text: 'blocked drainage',
      intake_session_id: 'INTAKE-TEST',
      confirmation_token: 'one-use-confirmation',
    },
    {}
  )

  const body = JSON.parse(captured.options.body)
  assert.equal(body.policy_evidence_text, 'blocked drainage')
  assert.equal(body.suggested_category, 'Blocked drainage')
  assert.equal(body.intake_session_id, 'INTAKE-TEST')
})

test('citizen tracking credentials are isolated by grievance in tab session storage', () => {
  assert.equal(saveTrackingCredential('GRV-1', 'credential-one'), true)
  assert.equal(saveTrackingCredential('GRV-2', 'credential-two'), true)
  assert.equal(getTrackingCredential('GRV-1'), 'credential-one')
  assert.equal(getTrackingCredential('GRV-2'), 'credential-two')
  assert.equal(getTrackingCredential('GRV-3'), '')
})

test('dashboard access is limited to supported staff roles and role-specific sections', () => {
  assert.equal(isStaffRole('ADMIN'), true)
  assert.equal(isStaffRole('DEPARTMENT_OFFICER'), true)
  assert.equal(isStaffRole('COLLECTOR'), true)
  assert.equal(isStaffRole('CITIZEN'), false)
  assert.deepEqual(getDashboardSections('DEPARTMENT_OFFICER'), ['overview', 'complaints'])
  assert.ok(getDashboardSections('COLLECTOR').includes('human-review'))
  assert.equal(getDashboardSections('CITIZEN').length, 0)
  assert.equal(canViewDashboardSection('ADMIN', 'human-review'), true)
  assert.equal(canViewDashboardSection('COLLECTOR', 'human-review'), true)
  assert.equal(canViewDashboardSection('DEPARTMENT_OFFICER', 'human-review'), false)
  assert.equal(canViewDashboardSection('UNKNOWN', 'human-review'), false)
  assert.equal(canViewDashboardSection('ADMIN', 'stale-section'), false)
})

test('explicit session cleanup clears the bearer token', () => {
  saveAccessToken('temporary-token')
  clearStaffSession()
  assert.equal(getAccessToken(), null)
})

test('Demo reissue capability is discovered without forwarding the staff token', async () => {
  saveAccessToken('admin-session-test-token')
  let captured
  const endpoint =
    '/admin/grievances/{grievance_id}/tracking-credential/reissue'
  globalThis.fetch = async (url, options) => {
    captured = { url, options }
    return response(200, {
      paths: {
        [endpoint]: { post: { responses: { '200': { description: 'success' } } } },
      },
    })
  }

  assert.equal(await getTrackingCredentialReissueAvailability(), true)
  assert.equal(captured.url.endsWith('/openapi.json'), true)
  assert.equal(captured.options.method, 'GET')
  assert.equal(captured.options.cache, 'no-store')
  assert.equal(captured.options.headers?.Authorization, undefined)
})

test('missing Demo reissue route is reported as unavailable without making a reissue call', async () => {
  let capturedUrl
  globalThis.fetch = async (url) => {
    capturedUrl = url
    return response(200, { paths: {} })
  }

  assert.equal(await getTrackingCredentialReissueAvailability(), false)
  assert.equal(capturedUrl.endsWith('/openapi.json'), true)
})

test('reissue request uses the authenticated session once and does not persist its response', async () => {
  saveAccessToken('admin-session-test-token')
  const requests = []
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options })
    return response(200, {
      grievance_id: 'GRV-B8B294F0',
      tracking_credential: 'synthetic-only-test-credential',
    })
  }

  const result = await reissueTrackingCredential(
    'GRV-B8B294F0',
    'Demo tracking credential recovery'
  )

  assert.equal(requests.length, 1)
  assert.ok(requests[0].url.endsWith(
    '/admin/grievances/GRV-B8B294F0/tracking-credential/reissue'
  ))
  assert.equal(requests[0].options.method, 'POST')
  assert.equal(requests[0].options.cache, 'no-store')
  assert.equal(
    requests[0].options.headers.Authorization,
    'Bearer admin-session-test-token'
  )
  assert.deepEqual(JSON.parse(requests[0].options.body), {
    reason: 'Demo tracking credential recovery',
  })
  assert.equal(result.tracking_credential, 'synthetic-only-test-credential')
  assert.deepEqual([...storage.values()], ['admin-session-test-token'])
})

test('officer detail helpers call SLA and duplicate-relationship endpoints with bearer auth', async () => {
  saveAccessToken('officer-demo-token')
  const requests = []
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options })
    return response(200, { grievance_id: 'GRV-1' })
  }

  await getGrievanceSla('GRV-1')
  await getGrievanceDuplicateRelationships('GRV-1')

  assert.equal(requests.length, 2)
  assert.equal(requests[0].url.endsWith('/admin/sla/grievances/GRV-1'), true)
  assert.equal(requests[0].options.headers.Authorization, 'Bearer officer-demo-token')
  assert.equal(requests[1].url.endsWith('/admin/duplicate-relationships/GRV-1'), true)
  assert.equal(requests[1].options.headers.Authorization, 'Bearer officer-demo-token')
})
