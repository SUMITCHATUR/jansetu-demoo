import { useState } from 'react'
import { loginStaff } from '../api/grievances'
import { clearStaffSession } from '../api/authSession'
import { BridgeMark } from './BridgeMark'
import { isStaffRole } from '../auth/roles'

export function StaffLogin({
  onAuthenticated,
  onNavigateCitizen,
  sessionExpired = false,
}) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  async function handleSubmit(event) {
    event.preventDefault()
    setError('')
    setLoading(true)
    try {
      const user = await loginStaff(username.trim(), password)
      setPassword('')
      if (!isStaffRole(user.role)) {
        clearStaffSession()
        setError('This account is not permitted to use the staff dashboard.')
        return
      }
      onAuthenticated(user)
    } catch (requestError) {
      if (requestError.code === 'AUTH_INVALID_CREDENTIALS') {
        setError('Invalid username or password.')
      } else if (requestError.code === 'NETWORK_ERROR') {
        setError('Cannot reach the JanSetu API. Check the connection and try again.')
      } else if (requestError.message === 'SESSION_STORAGE_UNAVAILABLE') {
        setError('Secure session storage is unavailable in this browser.')
      } else {
        setError('Unable to sign in. Please try again.')
      }
    } finally {
      setLoading(false)
    }
  }

  return (
    <main className="staff-login-shell">
      <section className="staff-login-card">
        <div className="staff-login-brand">
          <BridgeMark className="staff-login-mark" />
          <div>
            <span>JANSETU AI</span>
            <strong>Command Center</strong>
          </div>
        </div>
        <div className="staff-login-intro">
          <span className="admin-breadcrumb">AUTHORIZED STAFF ACCESS</span>
          <h1>Sign in</h1>
          <p>Use your administrator, department officer, or collector account.</p>
        </div>
        {sessionExpired && (
          <div className="admin-alert admin-alert-error" role="status">
            Your session expired. Sign in again to continue.
          </div>
        )}
        <form className="staff-login-form" onSubmit={handleSubmit}>
          <label htmlFor="staff-username">Username</label>
          <input
            id="staff-username"
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            required
            minLength={3}
            maxLength={100}
          />
          <label htmlFor="staff-password">Password</label>
          <input
            id="staff-password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
            maxLength={1024}
          />
          {error && (
            <div className="admin-alert admin-alert-error" role="alert">
              {error}
            </div>
          )}
          <button className="admin-btn-primary" type="submit" disabled={loading}>
            {loading ? 'Verifying…' : 'Sign in securely'}
          </button>
        </form>
        <p className="staff-login-note">
          Staff accounts are provisioned by an administrator. Public registration is not available.
        </p>
        <a
          className="staff-login-portal-link"
          href="/"
          onClick={(event) => {
            event.preventDefault()
            onNavigateCitizen()
          }}
        >
          Return to citizen portal
        </a>
      </section>
    </main>
  )
}
