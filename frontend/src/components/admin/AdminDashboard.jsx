import { useCallback, useEffect, useState } from 'react'
import {
  API_BASE_URL,
  adminListGrievances,
  getAllGrievances,
  getActionsOverview,
  getCaseMemoryOverview,
  getCurrentStaffUser,
  getDepartmentDirectory,
  getMasterStatus,
  getTrackingCredentialReissueAvailability,
} from '../../api/grievances'
import { BridgeMark } from '../BridgeMark'
import { ActionMonitorSection } from './ActionMonitorSection'
import { AIObservabilitySection } from './AIObservabilitySection'
import './AdminDashboard.css'
import { AuditLogsSection } from './AuditLogsSection'
import { CaseMemorySection } from './CaseMemorySection'
import { DuplicateDetectionSection } from './DuplicateDetectionSection'
import { ComplaintDetailModal } from './ComplaintDetailModal'
import { ComplaintsTable } from './ComplaintsTable'
import { HumanReviewSection } from './HumanReviewSection'
import { OverviewSection } from './OverviewSection'
import { RecurringHotspotsSection } from './RecurringHotspotsSection'
import { SlaMonitoringSection } from './SlaMonitoringSection'
import { TrackingCredentialRecovery } from './TrackingCredentialRecovery'
import { formatAdminDate, isHumanReviewCase, resolveAdminError } from './adminUtils'
import { canViewDashboardSection } from '../../auth/roles'
import { OfficerComplaintModal } from './OfficerComplaintModal'
import {
  canShowCredentialRecovery,
  getCredentialRecoveryAvailabilityMessage,
} from './trackingCredentialRecoveryState'
import { TaskWorkflowSection } from './TaskWorkflowSection'

const NAV_ITEMS = [
  { id: 'overview', label: 'Dashboard Overview', code: '01' },
  { id: 'complaints', label: 'Complaint Management', code: '02' },
  { id: 'human-review', label: 'Human Review Queue', code: '03' },
  { id: 'audit-logs', label: 'Audit Logs', code: '04' },
  { id: 'sla', label: 'SLA Monitoring', code: '05' },
  { id: 'actions', label: 'Action & Notifications', code: '06' },
  { id: 'case-memory', label: 'Case Memory (RAG)', code: '07' },
  { id: 'ai-observability', label: 'AI Observability', code: '08' },
  { id: 'duplicate-detection', label: 'Duplicate Detection', code: '09' },
  { id: 'task-workflow', label: 'Task Workflow', code: '10' },
]

export function AdminDashboard({ user, onLogout, onNavigateCitizen }) {
  return (
    <AdminWorkspace
      user={user}
      onLogout={onLogout}
      onNavigateCitizen={onNavigateCitizen}
    />
  )
}

function AdminWorkspace({ user, onLogout, onNavigateCitizen }) {
  const [activeSection, setActiveSection] = useState('overview')
  const [grievances, setGrievances] = useState([])
  const [masterStatus, setMasterStatus] = useState(null)
  const [actionOverview, setActionOverview] = useState(null)
  const [directory, setDirectory] = useState([])
  const [caseMemoryOverview, setCaseMemoryOverview] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [lastSyncedAt, setLastSyncedAt] = useState(null)
  const { role, user_id: userId, username } = user

  const [statusFilter, setStatusFilter] = useState('ALL')
  const [selectedGrievanceId, setSelectedGrievanceId] = useState(null)
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [credentialRecoveryAccess, setCredentialRecoveryAccess] = useState(null)
  const [credentialRecoveryOpen, setCredentialRecoveryOpen] = useState(false)
  const [credentialRecoveryAttempted, setCredentialRecoveryAttempted] = useState(false)
  const credentialRecoveryIdentity = `${role}:${userId}:${username}`

  useEffect(() => {
    let active = true
    if (role !== 'ADMIN') return () => { active = false }

    getCurrentStaffUser()
      .then(async (verifiedUser) => {
        const identityMatches =
          verifiedUser.role === 'ADMIN' &&
          verifiedUser.user_id === userId &&
          verifiedUser.username === username
        if (!identityMatches) {
          return {
            verifiedUser,
            backendDemoCapability: false,
            availability: 'identity-mismatch',
          }
        }
        const backendDemoCapability =
          active && await getTrackingCredentialReissueAvailability()
        return {
          verifiedUser,
          backendDemoCapability,
          availability: backendDemoCapability ? 'available' : 'backend-unavailable',
        }
      })
      .then(({ verifiedUser, backendDemoCapability, availability }) => {
        if (active) {
          setCredentialRecoveryAccess({
            identity: credentialRecoveryIdentity,
            availability,
            enabled: canShowCredentialRecovery({
              dashboardUser: { role, user_id: userId, username },
              verifiedUser,
              backendDemoCapability,
            }),
          })
        }
      })
      .catch(() => {
        if (active) {
          setCredentialRecoveryAccess({
            identity: credentialRecoveryIdentity,
            availability: 'verification-failed',
            enabled: false,
          })
        }
      })

    return () => {
      active = false
    }
  }, [role, userId, username, credentialRecoveryIdentity])

  const credentialRecoveryEnabled =
    role === 'ADMIN' &&
    credentialRecoveryAccess?.identity === credentialRecoveryIdentity &&
    credentialRecoveryAccess.enabled === true
  const credentialRecoveryAvailability =
    credentialRecoveryAccess?.identity === credentialRecoveryIdentity
      ? credentialRecoveryAccess.availability
      : 'checking'

  const loadGrievances = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      if (user.role === 'ADMIN') {
        const [grievanceRows, masterInfo, actionsInfo, dirRows, memoryOverview] = await Promise.all([
          adminListGrievances(),
          getMasterStatus(),
          getActionsOverview(),
          getDepartmentDirectory(),
          getCaseMemoryOverview(),
        ])
        setGrievances(Array.isArray(grievanceRows) ? grievanceRows : [])
        setMasterStatus(masterInfo || null)
        setActionOverview(actionsInfo || null)
        setDirectory(Array.isArray(dirRows) ? dirRows : [])
        setCaseMemoryOverview(memoryOverview || null)
      } else if (user.role === 'COLLECTOR') {
        const grievanceRows = await adminListGrievances()
        setGrievances(Array.isArray(grievanceRows) ? grievanceRows : [])
        setMasterStatus(null)
        setActionOverview(null)
        setDirectory([])
        setCaseMemoryOverview(null)
      } else {
        const grievanceRows = await getAllGrievances()
        setGrievances(Array.isArray(grievanceRows) ? grievanceRows : [])
        setMasterStatus(null)
        setActionOverview(null)
        setDirectory([])
        setCaseMemoryOverview(null)
      }
      setLastSyncedAt(new Date().toISOString())
    } catch (err) {
      setError(resolveAdminError(err, 'Unable to load grievances from backend.'))
    } finally {
      setLoading(false)
    }
  }, [user.role])

  useEffect(() => {
    let active = true
    Promise.resolve().then(() => {
      if (active) loadGrievances()
    })
    return () => {
      active = false
    }
  }, [loadGrievances])

  const humanReviewCount = grievances.filter(isHumanReviewCase).length
  const failedActionsCount = actionOverview?.failed_actions_count || 0

  const visibleNavItems = NAV_ITEMS.filter((item) =>
    canViewDashboardSection(user.role, item.id)
  )
  const activeNav =
    visibleNavItems.find((item) => item.id === activeSection) || visibleNavItems[0]

  function handleSelectNav(id) {
    if (!canViewDashboardSection(user.role, id)) return
    setActiveSection(id)
    setMobileMenuOpen(false)
  }

  return (
    <div className="admin-shell">
      <aside className={`admin-sidebar ${mobileMenuOpen ? 'open' : ''}`}>
        <div className="admin-brand">
          <BridgeMark className="admin-brand-mark" />
          <div>
            <strong>JanSetu AI</strong>
            <span>JanSetu Command Center</span>
          </div>
        </div>

        <div className="admin-demo-pill">
          <strong>
            {user.role === 'ADMIN'
              ? 'Administrator Console'
              : user.role === 'COLLECTOR'
                ? 'Collector District Workspace'
                : user.universal_department_access
                  ? 'Officer Command Workspace'
                  : 'Department Workspace'}
          </strong>
          <span>
            {user.role === 'ADMIN'
              ? 'System-wide authorized access'
              : user.role === 'COLLECTOR'
                ? 'District-scoped read-only access'
                : user.universal_department_access
                  ? 'All active departments (Demo mode)'
                  : 'Department-scoped case access'}
          </span>
        </div>

        <nav className="admin-nav" aria-label="JanSetu Command Center navigation">
          {visibleNavItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`admin-nav-btn ${activeSection === item.id ? 'active' : ''}`}
              onClick={() => handleSelectNav(item.id)}
            >
              <span className="admin-nav-code">{item.code}</span>
              <span className="admin-nav-label">{item.label}</span>
              {item.id === 'human-review' && humanReviewCount > 0 && (
                <span className="admin-nav-count">{humanReviewCount}</span>
              )}
              {item.id === 'actions' && failedActionsCount > 0 && (
                <span className="admin-nav-count danger">{failedActionsCount}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="admin-sidebar-footer">
          {user.role === 'ADMIN' && (
            <>
              <div className="admin-endpoint-tag">
                <span>Category Master</span>
                <code>
                  {masterStatus
                    ? masterStatus.available
                      ? `Active (${masterStatus.record_count} entries)`
                      : 'MASTER_DATA_UNAVAILABLE'
                    : 'Checking…'}
                </code>
              </div>
              <div className="admin-endpoint-tag">
                <span>Department Directory</span>
                <code>{directory.length > 0 ? `Active (${directory.length} entries)` : 'Unavailable'}</code>
              </div>
              <div className="admin-endpoint-tag">
                <span>API Base URL</span>
                <code>{API_BASE_URL}</code>
              </div>
            </>
          )}
          <a
            href="/"
            className="admin-portal-switch"
            onClick={(event) => {
              if (onNavigateCitizen) {
                event.preventDefault()
                onNavigateCitizen()
              }
            }}
          >
            ← JanSetu Citizen Portal
          </a>
          <button type="button" className="admin-portal-switch" onClick={onLogout}>
            Sign out
          </button>
        </div>
      </aside>

      <div className="admin-main-wrap">
        <header className="admin-topbar">
          <div className="admin-topbar-left">
            <button
              type="button"
              className="admin-mobile-toggle"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              aria-label="Toggle navigation menu"
            >
              ☰
            </button>
            <div>
              <span className="admin-breadcrumb">JANSETU AI · JANSETU COMMAND CENTER</span>
              <h1>{activeNav.label}</h1>
            </div>
          </div>

          <div className="admin-topbar-right">
            {masterStatus && (
              <span
                className={`admin-master-pill ${
                  masterStatus.available ? 'master-ready' : 'master-missing'
                }`}
                title={masterStatus.evaluation_notice || masterStatus.message}
              >
                {masterStatus.available
                  ? masterStatus.classification === 'APPLICATION_CONFIGURED_EVALUATION'
                    ? `Eval Policy: ${masterStatus.record_count} Active (Simulated)`
                    : `Category Master: ${masterStatus.record_count} Active`
                  : 'Master Data Unavailable'}
              </span>
            )}

            <div className="admin-sync-info">
              <span>Last synced</span>
              <strong>{lastSyncedAt ? formatAdminDate(lastSyncedAt) : 'Not synced'}</strong>
            </div>

            <button
              type="button"
              className="admin-btn-primary"
              onClick={loadGrievances}
              disabled={loading}
            >
              {loading ? 'Syncing…' : 'Sync Data'}
            </button>
          </div>
        </header>

        <main className="admin-content">
          {error && (
            <div className="admin-alert admin-alert-error admin-global-error" role="alert">
              <div>
                <strong>Backend Connection Issue:</strong> {error}
              </div>
              <button type="button" className="admin-btn-secondary" onClick={loadGrievances}>
                Retry
              </button>
            </div>
          )}

          {activeSection === 'overview' && (
            <OverviewSection
              grievances={grievances}
              masterStatus={masterStatus}
              actionOverview={actionOverview}
              loading={loading}
              userRole={user.role}
              onSelectComplaint={setSelectedGrievanceId}
              onNavigateSection={handleSelectNav}
              onFilterStatus={setStatusFilter}
            />
          )}

          {activeSection === 'complaints' && (
            <>
              {user.role === 'ADMIN' && (
                <section
                  className="tracking-recovery-admin-area"
                  aria-labelledby="tracking-recovery-admin-area-title"
                >
                  <div>
                    <span className="admin-modal-kicker">ADMIN ONLY · LOCAL DEMO</span>
                    <h2 id="tracking-recovery-admin-area-title">
                      Tracking Credential Recovery
                    </h2>
                    <p>
                      Reissue a citizen tracking credential only when the guarded Demo
                      capability is available.
                    </p>
                    {(!credentialRecoveryEnabled || credentialRecoveryAttempted) && (
                      <p className="tracking-recovery-status" role="status">
                        {credentialRecoveryAttempted
                          ? 'A recovery request was already attempted this dashboard session. Do not retry; verify the audit record first.'
                          : getCredentialRecoveryAvailabilityMessage(
                              credentialRecoveryAvailability
                            )}
                      </p>
                    )}
                  </div>
                  {credentialRecoveryEnabled && !credentialRecoveryAttempted && (
                    <button
                      type="button"
                      className="admin-btn-primary"
                      onClick={() => setCredentialRecoveryOpen(true)}
                    >
                      Open recovery
                    </button>
                  )}
                </section>
              )}
              <ComplaintsTable
                grievances={grievances}
                masterStatus={masterStatus}
                loading={loading}
                userRole={user.role}
                statusFilter={statusFilter}
                onStatusFilterChange={setStatusFilter}
                onRefresh={loadGrievances}
                onSelectComplaint={setSelectedGrievanceId}
              />
            </>
          )}

          {activeSection === 'human-review' &&
            canViewDashboardSection(user.role, activeSection) && (
              <HumanReviewSection
                grievances={grievances}
                masterStatus={masterStatus}
                loading={loading}
                userRole={user.role}
                onRefresh={loadGrievances}
                onSelectComplaint={setSelectedGrievanceId}
              />
            )}

          {activeSection === 'audit-logs' && (
            <AuditLogsSection
              grievances={grievances}
              onSelectComplaint={setSelectedGrievanceId}
            />
          )}

          {activeSection === 'sla' && (
            <>
              <SlaMonitoringSection userRole={user.role} />
              {(user.role === 'ADMIN' || user.role === 'COLLECTOR') && (
                <RecurringHotspotsSection
                  onSelectGrievance={
                    user.role === 'ADMIN' ? setSelectedGrievanceId : undefined
                  }
                />
              )}
            </>
          )}

          {activeSection === 'actions' && (
            <ActionMonitorSection
              actionOverview={actionOverview}
              directory={directory}
              loading={loading}
              onRefresh={loadGrievances}
              onSelectComplaint={setSelectedGrievanceId}
            />
          )}

          {activeSection === 'case-memory' && (
            <CaseMemorySection
              caseMemoryOverview={caseMemoryOverview}
              loading={loading}
              onRefresh={loadGrievances}
              onSelectComplaint={setSelectedGrievanceId}
            />
          )}

          {activeSection === 'duplicate-detection' && (
            <DuplicateDetectionSection onSelectComplaint={setSelectedGrievanceId} />
          )}

          {activeSection === 'ai-observability' && <AIObservabilitySection />}

          {activeSection === 'task-workflow' && (
            <TaskWorkflowSection
              user={user}
              onRefresh={loadGrievances}
              onSelectComplaint={setSelectedGrievanceId}
            />
          )}
        </main>
      </div>

      {selectedGrievanceId && user.role !== 'COLLECTOR' && (user.role === 'DEPARTMENT_OFFICER' ? (
        <OfficerComplaintModal
          key={selectedGrievanceId}
          grievanceId={selectedGrievanceId}
          onClose={() => setSelectedGrievanceId(null)}
          onStatusUpdated={loadGrievances}
        />
      ) : (
        <ComplaintDetailModal
          key={selectedGrievanceId}
          grievanceId={selectedGrievanceId}
          userRole={user.role}
          onClose={() => setSelectedGrievanceId(null)}
          onStatusUpdated={loadGrievances}
        />
      ))}
      {credentialRecoveryOpen && credentialRecoveryEnabled && user.role === 'ADMIN' && (
        <TrackingCredentialRecovery
          onClose={() => setCredentialRecoveryOpen(false)}
          onAttempt={() => setCredentialRecoveryAttempted(true)}
        />
      )}
    </div>
  )
}
