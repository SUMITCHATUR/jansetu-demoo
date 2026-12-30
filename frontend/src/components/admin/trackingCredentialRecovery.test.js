import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  canShowCredentialRecovery,
  CREDENTIAL_RECOVERY_OUTCOME_ERROR,
  credentialRecoveryReducer,
  getCredentialRecoveryAvailabilityMessage,
  initialCredentialRecoveryState,
} from './trackingCredentialRecoveryState.js'

const activeDemoAdmin = {
  user_id: 17,
  username: 'admin_demo',
  role: 'ADMIN',
}

test('credential recovery visibility requires the same verified active Admin and Demo capability', () => {
  assert.equal(
    canShowCredentialRecovery({
      dashboardUser: activeDemoAdmin,
      verifiedUser: { ...activeDemoAdmin },
      backendDemoCapability: true,
    }),
    true
  )

  for (const { verifiedUser, backendDemoCapability } of [
    { verifiedUser: { ...activeDemoAdmin, role: 'DEPARTMENT_OFFICER' }, backendDemoCapability: true },
    { verifiedUser: { ...activeDemoAdmin, username: 'other_admin' }, backendDemoCapability: true },
    { verifiedUser: { ...activeDemoAdmin, user_id: 18 }, backendDemoCapability: true },
    { verifiedUser: { ...activeDemoAdmin }, backendDemoCapability: false },
  ]) {
    assert.equal(
      canShowCredentialRecovery({
        dashboardUser: activeDemoAdmin,
        verifiedUser,
        backendDemoCapability,
      }),
      false
    )
  }
})

test('Admin recovery area explains unavailable or unverified capability without enabling the action', () => {
  assert.match(
    getCredentialRecoveryAvailabilityMessage('backend-unavailable'),
    /guarded Demo recovery endpoint/
  )
  assert.match(
    getCredentialRecoveryAvailabilityMessage('verification-failed'),
    /Recovery remains disabled/
  )
  assert.match(
    getCredentialRecoveryAvailabilityMessage('identity-mismatch'),
    /Recovery remains disabled/
  )
  assert.equal(getCredentialRecoveryAvailabilityMessage('available'), '')
})

test('one-time credential state is cleared when its reveal modal closes or the page unloads', () => {
  const started = credentialRecoveryReducer(initialCredentialRecoveryState, {
    type: 'request-started',
  })
  const revealed = credentialRecoveryReducer(started, {
    type: 'request-succeeded',
    credential: 'synthetic-only-test-credential',
  })
  assert.equal(revealed.credentialVisible, true)
  assert.equal(revealed.credential, 'synthetic-only-test-credential')

  const closed = credentialRecoveryReducer(revealed, {
    type: 'credential-closed',
  })
  assert.equal(closed.credentialVisible, false)
  assert.equal(closed.credential, '')
  assert.equal(closed.attempted, true)

  const unloaded = credentialRecoveryReducer(revealed, { type: 'clear' })
  assert.equal(unloaded.credentialVisible, false)
  assert.equal(unloaded.credential, '')
  assert.equal(unloaded.attempted, false)
})

test('ambiguous errors are generic and prevent a second reissue attempt', () => {
  const started = credentialRecoveryReducer(initialCredentialRecoveryState, {
    type: 'request-started',
  })
  const failed = credentialRecoveryReducer(started, { type: 'request-failed' })
  assert.equal(failed.error, CREDENTIAL_RECOVERY_OUTCOME_ERROR)
  assert.equal(failed.attempted, true)
  assert.equal(failed.credential, '')
  assert.equal(
    credentialRecoveryReducer(failed, { type: 'request-started' }),
    failed
  )
})
