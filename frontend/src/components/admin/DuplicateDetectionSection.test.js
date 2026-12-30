import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

let viteServer
let DuplicateDetectionSection
let DuplicateErrorAlert

const INCIDENT_GROUP = {
  group_id: 'INC-47AB131C',
  confirmed: true,
  grievance_ids: ['GRV-94F38AEA', 'GRV-A1BD6F1C'],
  primary: {
    primary_grievance_id: 'GRV-A1BD6F1C',
    selected_by: 'admin_demo',
  },
  created_by: 'admin_demo',
  created_at: '2026-12-22T10:00:00Z',
}

before(async () => {
  viteServer = await createServer({
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  })
  const mod = await viteServer.ssrLoadModule(
    '/src/components/admin/DuplicateDetectionSection.jsx'
  )
  DuplicateDetectionSection = mod.DuplicateDetectionSection
  DuplicateErrorAlert = mod.DuplicateErrorAlert
})

after(async () => {
  if (viteServer) {
    await viteServer.close()
  }
})

test('error alert renders a visible role=alert message', () => {
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateErrorAlert, {
      message: 'Enter a review reason before executing the assignment.',
    })
  )
  assert.match(markup, /role="alert"/)
  assert.match(markup, /Enter a review reason before executing the assignment\./)
})

test('error alert renders nothing when there is no message', () => {
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateErrorAlert, { message: '' })
  )
  assert.equal(markup, '')
})

test('confirmed group renders persisted primary and assign controls', () => {
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateDetectionSection, {
      onSelectComplaint: () => {},
      initialOverview: {
        candidates: [],
        incident_groups: [INCIDENT_GROUP],
      },
    })
  )
  assert.match(markup, /INC-47AB131C/)
  assert.match(markup, /Saved: GRV-A1BD6F1C/)
  assert.match(markup, /Save Primary/)
  assert.match(markup, /Review &amp; Assign Primary|Review & Assign Primary/)
  assert.match(markup, /GRV-94F38AEA/)
  assert.match(markup, /GRV-A1BD6F1C/)
})

test('validation error is visible inside the Confirmed Incident Groups card', () => {
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateDetectionSection, {
      onSelectComplaint: () => {},
      initialOverview: {
        candidates: [],
        incident_groups: [INCIDENT_GROUP],
      },
      initialError: 'Enter a review reason before executing the assignment.',
    })
  )
  const cardHeading = markup.indexOf('Confirmed Incident Groups')
  assert.ok(cardHeading > -1)
  // The alert rendered inside the Confirmed Incident Groups card is the last
  // role="alert" in the markup (that card is the final section).
  const lastAlert = markup.lastIndexOf('role="alert"')
  assert.ok(lastAlert > cardHeading)
  assert.match(
    markup.slice(lastAlert),
    /Enter a review reason before executing the assignment\./
  )
})

test('API error message is visible inside the Confirmed Incident Groups card', () => {
  const apiError = 'Select the primary complaint before assignment.'
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateDetectionSection, {
      onSelectComplaint: () => {},
      initialOverview: {
        candidates: [],
        incident_groups: [INCIDENT_GROUP],
      },
      initialError: apiError,
    })
  )
  const cardHeading = markup.indexOf('Confirmed Incident Groups')
  const lastAlert = markup.lastIndexOf('role="alert"')
  assert.ok(lastAlert > cardHeading)
  assert.ok(markup.slice(lastAlert).includes(apiError))
})

test('empty overview shows the no-groups notice instead of controls', () => {
  const markup = renderToStaticMarkup(
    React.createElement(DuplicateDetectionSection, {
      onSelectComplaint: () => {},
      initialOverview: { candidates: [], incident_groups: [] },
    })
  )
  assert.match(markup, /No confirmed incident groups yet\./)
  assert.doesNotMatch(markup, /Review & Assign Primary/)
})
