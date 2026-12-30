export const STAFF_ROLES = Object.freeze([
  'ADMIN',
  'DEPARTMENT_OFFICER',
  'COLLECTOR',
])

export const ADMIN_SECTIONS = Object.freeze([
  'overview',
  'complaints',
  'human-review',
  'audit-logs',
  'sla',
  'actions',
  'case-memory',
  'ai-observability',
  'duplicate-detection',
  'task-workflow',
])

export const OFFICER_SECTIONS = Object.freeze([
  'overview',
  'complaints',
  'task-workflow',
])

export const COLLECTOR_SECTIONS = Object.freeze([
  'overview',
  'human-review',
  'sla',
])

export function isStaffRole(role) {
  return STAFF_ROLES.includes(role)
}

export function getDashboardSections(role) {
  if (role === 'ADMIN') return ADMIN_SECTIONS
  if (role === 'DEPARTMENT_OFFICER') return OFFICER_SECTIONS
  if (role === 'COLLECTOR') return COLLECTOR_SECTIONS
  return []
}

export function canViewDashboardSection(role, section) {
  return getDashboardSections(role).includes(section)
}
