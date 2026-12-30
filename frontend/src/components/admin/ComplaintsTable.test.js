import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let viteServer
let ComplaintsTable

before(async () => {
  viteServer = await createServer({
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  })
  const mod = await viteServer.ssrLoadModule('/src/components/admin/ComplaintsTable.jsx')
  ComplaintsTable = mod.ComplaintsTable
})

after(async () => {
  if (viteServer) {
    await viteServer.close()
  }
})

const SAMPLE_OFFICER_GRIEVANCES = [
  {
    grievance_id: 'GRV-853334B3',
    complaint_text: 'Streetlight pole near Ward 4 has not worked for 3 nights.',
    location: 'Nanded city',
    category: 'Street Lighting and Electricity',
    subcategory: 'Streetlight not working',
    department: 'Electricity Distribution Department',
    assigned_officer: 'Demo Electricity Distribution Department Officer - Nanded',
    officer_assignment_status: 'ASSIGNED',
    policy_status: 'APPROVED',
    requires_human_review: false,
    sensitive: false,
    sla_days: 5,
    sla_status: 'ON_TRACK',
    due_at: '2026-12-26T10:00:00Z',
    status: 'Assigned',
    created_at: '2026-12-21T10:00:00Z',
  },
  {
    grievance_id: 'GRV-A1BD6F1C',
    complaint_text: 'Irregular drinking water supply in Ward 3 residential lane.',
    location: 'Nanded',
    category: 'Water Supply',
    subcategory: 'Irregular water supply',
    department: 'Water Supply Department',
    assigned_officer: 'Demo Water Supply Department Officer - Nanded',
    officer_assignment_status: 'ASSIGNED',
    policy_status: 'APPROVED',
    requires_human_review: false,
    sensitive: false,
    sla_days: 5,
    sla_status: 'ON_TRACK',
    due_at: '2026-12-26T09:00:00Z',
    status: 'Assigned',
    created_at: '2026-12-21T09:00:00Z',
  },
  {
    grievance_id: 'GRV-81F5C646',
    complaint_text: 'Missed waste collection along market lane for four days.',
    location: 'Nanded Ward 5',
    category: 'Sanitation and Waste',
    subcategory: 'Missed waste collection',
    department: 'Sanitation Department',
    assigned_officer: 'Demo Sanitation Officer - Ward 5',
    officer_assignment_status: 'ASSIGNED',
    policy_status: 'APPROVED',
    requires_human_review: false,
    sensitive: false,
    sla_days: 2,
    sla_status: 'ON_TRACK',
    due_at: '2026-12-23T08:00:00Z',
    status: 'Reopened',
    created_at: '2026-12-21T08:00:00Z',
  },
  {
    grievance_id: 'GRV-C48F4F4A',
    complaint_text: 'Deep potholes on main Shivaji Nagar bus stand road.',
    location: 'Shivaji Nagar, Nanded',
    category: 'Roads and Infrastructure',
    subcategory: 'Potholes / damaged roads',
    department: 'Public Works Department',
    assigned_officer: null,
    officer_assignment_status: 'PENDING_OFFICER_ASSIGNMENT',
    policy_status: 'APPROVED',
    requires_human_review: false,
    sensitive: false,
    sla_days: 5,
    sla_status: 'ON_TRACK',
    due_at: '2026-12-26T07:00:00Z',
    status: 'In Progress',
    created_at: '2026-12-21T07:00:00Z',
  },
]

function stripTags(html) {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
}


test('ComplaintsTable displays verified SLA for sensitive human-review cases while keeping routing hidden', () => {
  const html = renderToStaticMarkup(
    React.createElement(ComplaintsTable, {
      grievances: [{
        grievance_id: 'GRV-B8B294F0',
        complaint_text: 'Sensitive case; open authorized review details.',
        location: null,
        category: 'Street Lighting and Electricity',
        subcategory: 'Exposed wire / electrical hazard',
        department: null,
        assigned_officer: null,
        officer_assignment_status: 'HUMAN_REVIEW_PENDING',
        policy_status: 'HUMAN_REVIEW_REQUIRED',
        requires_human_review: true,
        sensitive: true,
        identity_hiding_required: true,
        sla_days: 1,
        sla_status: 'BREACHED',
        due_at: '2026-12-19T11:16:39Z',
        status: 'Under Review',
        created_at: '2026-12-18T11:16:39Z',
      }],
      masterStatus: null,
      loading: false,
      userRole: 'ADMIN',
      statusFilter: 'ALL',
      onStatusFilterChange: () => {},
      onRefresh: () => {},
      onSelectComplaint: () => {},
    })
  )

  const tbodyMatch = html.match(/<tbody>(.*?)<\/tbody>/)
  assert.ok(tbodyMatch, 'tbody must render')

  const rowMatch = tbodyMatch[1].match(/<tr[^>]*>(.*?)<\/tr>/)
  assert.ok(rowMatch, 'sensitive grievance row must render')

  const cells = Array.from(
    rowMatch[1].matchAll(/<td[^>]*>(.*?)<\/td>/g),
    (m) => stripTags(m[1])
  )

  assert.equal(cells.length, 15)
  assert.equal(cells[0], 'GRV-B8B294F0')
  assert.equal(cells[5], '—')
  assert.equal(cells[6], 'Human Review')
  assert.equal(cells[7], 'Human Review')
  assert.equal(cells[8], 'HUMAN REVIEW REQUIRED')
  assert.ok(cells[9].includes('1d'))
  assert.ok(cells[9].includes('BREACHED'))
  assert.ok(!cells[9].includes('SLA_UNAVAILABLE'))
  assert.equal(cells[10], 'Under Review')
})

test('ComplaintsTable aligns all 15 headers and cells across Electricity, Water Supply, Sanitation, and Public Works', () => {
  const html = renderToStaticMarkup(
    React.createElement(ComplaintsTable, {
      grievances: SAMPLE_OFFICER_GRIEVANCES,
      masterStatus: null,
      loading: false,
      userRole: 'DEPARTMENT_OFFICER',
      statusFilter: 'ALL',
      onStatusFilterChange: () => {},
      onRefresh: () => {},
      onSelectComplaint: () => {},
    })
  )

  const headers = Array.from(html.matchAll(/<th[^>]*>(.*?)<\/th>/g), (m) => stripTags(m[1]))
  assert.deepEqual(headers, [
    'Grievance ID',
    'Complaint Description',
    'Location',
    'Category',
    'Subcategory',
    'Department',
    'Routing Status',
    'Assigned Officer',
    'Policy Decision',
    'SLA Due',
    'Current Status',
    'Reopens',
    'Escalation',
    'Submission Date',
    'Action',
  ])

  const tbodyMatch = html.match(/<tbody>(.*?)<\/tbody>/)
  assert.ok(tbodyMatch, 'tbody must render')
  const rows = Array.from(tbodyMatch[1].matchAll(/<tr[^>]*>(.*?)<\/tr>/g), (m) => m[1])
  assert.equal(rows.length, 4)

  const parsedRows = rows.map((rowHtml) =>
    Array.from(rowHtml.matchAll(/<td[^>]*>(.*?)<\/td>/g), (m) => stripTags(m[1]))
  )

  for (const cells of parsedRows) {
    assert.equal(cells.length, headers.length)
  }

  // Electricity row
  assert.equal(parsedRows[0][0], 'GRV-853334B3')
  assert.equal(parsedRows[0][3], 'Street Lighting and Electricity')
  assert.equal(parsedRows[0][4], 'Streetlight not working')
  assert.equal(parsedRows[0][5], 'Electricity Distribution Department')
  assert.equal(parsedRows[0][6], 'Assigned')
  assert.equal(parsedRows[0][7], 'Demo Electricity Distribution Department Officer - Nanded')
  assert.equal(parsedRows[0][8], 'APPROVED')
  assert.ok(parsedRows[0][9].includes('5d') && parsedRows[0][9].includes('ON_TRACK'))
  assert.equal(parsedRows[0][10], 'Assigned')
  assert.equal(parsedRows[0][14], 'View Details')

  // Water Supply row
  assert.equal(parsedRows[1][0], 'GRV-A1BD6F1C')
  assert.equal(parsedRows[1][3], 'Water Supply')
  assert.equal(parsedRows[1][4], 'Irregular water supply')
  assert.equal(parsedRows[1][5], 'Water Supply Department')

  // Sanitation row
  assert.equal(parsedRows[2][0], 'GRV-81F5C646')
  assert.equal(parsedRows[2][3], 'Sanitation and Waste')
  assert.equal(parsedRows[2][4], 'Missed waste collection')
  assert.equal(parsedRows[2][5], 'Sanitation Department')
  assert.equal(parsedRows[2][10], 'Reopened')

  // Public Works row (pending officer assignment)
  assert.equal(parsedRows[3][0], 'GRV-C48F4F4A')
  assert.equal(parsedRows[3][3], 'Roads and Infrastructure')
  assert.equal(parsedRows[3][4], 'Potholes / damaged roads')
  assert.equal(parsedRows[3][5], 'Public Works Department')
  assert.equal(parsedRows[3][6], 'Assigned')
  assert.equal(parsedRows[3][7], 'Pending Officer')
  assert.equal(parsedRows[3][10], 'In Progress')
})


