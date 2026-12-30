import { randomUUID } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url))
const projectRoot = path.resolve(scriptDirectory, '..', '..')
const backendDirectory = path.join(projectRoot, 'backend')
const frontendOrigin = process.env.JANSETU_BROWSER_FRONTEND_URL || 'http://127.0.0.1:5173'
const staffPassword = (runId) => `BrowserTest-${runId}-Only!`
const results = {
  scenarios: {},
  apiRequestCount: 0,
  consoleErrorCount: 0,
  pageErrorCount: 0,
  externalRequestCount: 0,
}

function invokeFixtures(action, payload) {
  const command = process.env.PYTHON || 'python'
  const child = spawnSync(
    command,
    ['-m', 'postgres_api_integration_tests.browser_fixtures', action],
    {
      cwd: backendDirectory,
      env: process.env,
      input: JSON.stringify(payload),
      encoding: 'utf8',
      windowsHide: true,
    },
  )
  if (child.error || child.status !== 0) {
    throw new Error('Isolated synthetic fixture operation failed.')
  }
  try {
    return JSON.parse(child.stdout)
  } catch {
    throw new Error('Isolated synthetic fixture operation returned invalid output.')
  }
}

async function login(page, username, password) {
  await page.goto(`${frontendOrigin}/admin`)
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: /sign in/i }).click()
  await page.getByRole('heading', { name: /command center|dashboard/i }).waitFor()
}

async function logout(page) {
  await page.getByRole('button', { name: /sign out|logout/i }).click()
  await page.getByLabel('Username').waitFor()
}

async function directApi(page, method, apiPath, body) {
  return page.evaluate(
    async ({ method, apiPath, body }) => {
      const token = window.sessionStorage.getItem('jansetu_staff_access_token')
      const response = await fetch(apiPath, {
        method,
        headers: {
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      })
      return { status: response.status }
    },
    { method, apiPath, body },
  )
}

async function run() {
  const runId = randomUUID().replaceAll('-', '')
  const fixtures = invokeFixtures('seed', { run_id: runId })
  const reviewNote = `Synthetic browser review ${runId}`
  const browser = await chromium.launch({
    headless: true,
    args: [
      '--disable-background-networking',
      '--disable-component-update',
      '--disable-sync',
      '--no-first-run',
      '--no-default-browser-check',
    ],
  })
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
    serviceWorkers: 'block',
  })
  const page = await context.newPage()
  const requestOrigins = new Set()
  page.on('console', (message) => {
    if (message.type() === 'error') results.consoleErrorCount += 1
  })
  page.on('pageerror', () => {
    results.pageErrorCount += 1
  })
  await context.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
      results.externalRequestCount += 1
      await route.abort()
      return
    }
    requestOrigins.add(url.origin)
    if (url.pathname.startsWith('/api/')) results.apiRequestCount += 1
    await route.continue()
  })

  try {
    await page.goto(frontendOrigin)
    await page.locator('.chat-composer input').fill(
      `BROWSER_CATEGORY=${fixtures.category}| The ${fixtures.subcategory} issue is affecting Ward 4 residents.`,
    )
    await page.locator('.chat-composer button[type="submit"]').click()
    await page.getByText(fixtures.category, { exact: true }).waitFor()
    await page.getByRole('button', { name: /confirm.*register|register.*complaint/i }).click()
    await page.locator('.created-card code').filter({ hasText: /^GRV-/ }).waitFor()
    const citizenId = await page.locator('code').filter({ hasText: /^GRV-/ }).last().textContent()
    if (!citizenId) throw new Error('Citizen registration did not return a grievance identifier.')
    results.scenarios.citizen_registration = 'passed'

    await login(page, fixtures.users.admin, staffPassword(runId))
    await page.getByText('/api', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Human Review Queue' }).click()
    await page.getByText(fixtures.grievances.review, { exact: true }).waitFor()
    await page
      .getByRole('row')
      .filter({ hasText: fixtures.grievances.review })
      .getByRole('button', { name: 'Review Case' })
      .click()
    const completeReview = page.getByRole('button', { name: 'Complete Human Review' })
    if (!(await completeReview.isDisabled())) {
      throw new Error('Review completion was enabled without a required note.')
    }
    await page.locator('#human-review-completion-note').fill(reviewNote)
    await completeReview.click()
    await page.getByRole('status').filter({ hasText: /review completed/i }).waitFor()
    results.scenarios.admin_review_completion = 'passed'

    await page.getByRole('button', { name: /duplicate detection/i }).click()
    await page.locator('#duplicate-grievance-id').fill(citizenId.trim())
    await page.getByRole('button', { name: 'Check Candidates' }).click()
    await page.getByText(/NO_DUPLICATE_FOUND/i).waitFor()
    results.scenarios.duplicate_detection = 'passed'

    await page.getByRole('button', { name: 'SLA Monitoring' }).click()
    await page.getByRole('button', { name: 'Load SLA data' }).click()
    await page.getByText(fixtures.grievances.sla, { exact: true }).waitFor()
    results.scenarios.sla_visibility = 'passed'

    await logout(page)
    await login(page, fixtures.users.officer, staffPassword(runId))
    if (await page.getByRole('button', { name: 'Human Review Queue' }).count()) {
      throw new Error('Officer was shown the Admin-only Human Review section.')
    }
    await page.getByRole('button', { name: 'Complaint Management' }).click()
    await page.getByText(fixtures.grievances.officer_case, { exact: true }).waitFor()
    if ((await page.locator('body').innerText()).includes(
      `Synthetic browser fixture ${fixtures.grievances.review}`,
    )) {
      throw new Error('Officer UI exposed sensitive grievance narrative text.')
    }
    const sensitiveDetails = await directApi(
      page,
      'GET',
      `/api/admin/grievances/${encodeURIComponent(fixtures.grievances.review)}`,
    )
    const protectedCompletion = await directApi(
      page,
      'POST',
      `/api/admin/grievances/${encodeURIComponent(fixtures.grievances.review)}/complete-review`,
      { note: 'Officer must not complete Admin review.' },
    )
    if (![403, 404].includes(sensitiveDetails.status)) {
      throw new Error('Officer accessed a restricted sensitive grievance.')
    }
    if (![403, 404].includes(protectedCompletion.status)) {
      throw new Error('Officer accessed the Admin-only review completion endpoint.')
    }
    results.scenarios.officer_privacy_and_restrictions = 'passed'

    await logout(page)
    await login(page, fixtures.users.collector, staffPassword(runId))
    await page.getByRole('button', { name: 'Human Review Queue' }).click()
    await page.getByText(fixtures.grievances.district_review, { exact: true }).waitFor()
    if (await page.getByText(fixtures.grievances.foreign_review, { exact: true }).count()) {
      throw new Error('Collector UI exposed a grievance from another district.')
    }
    if ((await page.locator('body').innerText()).includes('Synthetic browser fixture')) {
      throw new Error('Collector UI exposed grievance narrative text.')
    }
    if (await page.getByRole('button', { name: 'Review Case' }).count()) {
      throw new Error('Collector was shown a grievance review mutation control.')
    }
    await page.getByRole('button', { name: 'SLA Monitoring' }).click()
    await page.getByRole('button', { name: 'Load SLA data' }).click()
    await page.getByText(/historical.*district|district.*historical/i).waitFor()
    await page.getByText('breached', { exact: true }).waitFor()
    if (await page.getByRole('button', { name: 'Acknowledge' }).count()) {
      throw new Error('Collector was shown an SLA mutation control.')
    }
    results.scenarios.collector_district_filtering = 'passed'
    results.scenarios.collector_historical_sla_limitation = 'passed'

    const persisted = invokeFixtures('verify', {
      run_id: runId,
      citizen_grievance_id: citizenId.trim(),
      review_note: reviewNote,
    })
    for (const [scenario, passed] of Object.entries(persisted)) {
      if (!passed) throw new Error(`Independent database verification failed: ${scenario}.`)
    }
    results.scenarios.independent_database_verification = 'passed'
    if (results.externalRequestCount || results.consoleErrorCount || results.pageErrorCount) {
      throw new Error('Browser runtime or external-request isolation check failed.')
    }
    if (!requestOrigins.has(new URL(frontendOrigin).origin) || results.apiRequestCount < 1) {
      throw new Error('Expected same-origin frontend API requests were not observed.')
    }
    results.runtime_and_network_isolation = 'passed'
  } finally {
    await context.close()
    await browser.close()
  }
}

run()
  .then(() => {
    process.stdout.write(`${JSON.stringify(results)}\n`)
  })
  .catch(() => {
    process.stderr.write('Isolated browser-to-API verification failed.\n')
    process.exitCode = 1
  })
