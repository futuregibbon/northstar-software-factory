import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from 'playwright-core'

const credentials = JSON.parse(await readFile(process.env.NORTHSTAR_BROWSER_ACCOUNTS, 'utf8'))
const origin = new URL(process.env.NORTHSTAR_BROWSER_ORIGIN)
assert.match(origin.origin, /^https:\/\/127\.0\.0\.1:\d+$/)
const browser = await chromium.launch({
  executablePath: process.env.NORTHSTAR_TEST_BROWSER,
  args: [`--ignore-certificate-errors-spki-list=${process.env.NORTHSTAR_BROWSER_CERT_PIN}`],
})
try {
  const context = await browser.newContext()
  const page = await context.newPage()
  page.setDefaultTimeout(8_000)

  async function login(user) {
    await page.getByLabel('Login').fill(credentials[user].login)
    await page.getByLabel('Password').fill(credentials[user].password)
    await page.getByRole('button', { name: 'Sign in' }).click()
    await page.getByRole('button', { name: 'Sign out' }).waitFor()
  }

  async function logout() {
    const response = page.waitForResponse((response) => response.url().endsWith('/auth/logout'))
    await page.getByRole('button', { name: 'Sign out' }).click()
    assert.equal((await response).status(), 204)
    await page.getByRole('button', { name: 'Sign in' }).waitFor()
  }

  const fixtureA = Promise.withResolvers()
  const release = Promise.withResolvers()
  const finished = Promise.withResolvers()
  let first = true
  await page.route('**/api/orders?**', async (route) => {
    if (!first) {
      await route.continue()
      return
    }
    first = false
    const response = await route.fetch()
    fixtureA.resolve({ status: response.status(), body: await response.json() })
    await release.promise
    try {
      await route.fulfill({ response })
    } catch (error) {
      if (!/already handled|cancel|invalid interception/i.test(String(error))) {
        finished.reject(error)
        return
      }
    }
    finished.resolve()
  })

  const anonymous = await context.request.post(new URL('/api/orders', origin).href, {
    data: '{', headers: { 'Content-Type': 'application/json' },
  })
  assert.equal(anonymous.status(), 401)
  assert.equal(anonymous.headers()['cache-control'], 'no-store')
  await page.goto(origin.href)
  await page.getByRole('button', { name: 'Sign in' }).waitFor()
  await login('operator-a')
  const held = await fixtureA.promise
  assert.equal(held.status, 200)
  assert.equal(held.body.items[0].customer_reference, 'A-only-1')
  const cookies = await context.cookies()
  assert.equal(cookies.length, 1)
  assert.equal(cookies[0].name, '__Host-northstar-session')
  assert.equal(cookies[0].sameSite, 'Strict')
  assert.equal(cookies[0].path, '/')
  assert.ok(cookies[0].secure && cookies[0].httpOnly)
  assert.deepEqual(await page.evaluate(() => [document.cookie, localStorage.length, sessionStorage.length]), ['', 0, 0])
  await page.getByLabel('Customer reference').fill('A private draft')

  await logout()
  assert.equal((await context.cookies()).length, 0)
  await login('operator-b')
  await page.getByRole('rowheader', { name: 'B-only-1', exact: true }).first().waitFor()
  release.resolve()
  await finished.promise
  assert.equal(await page.getByText('A-only-1', { exact: true }).count(), 0)
  assert.equal(await page.getByLabel('Customer reference').inputValue(), '')

  await page.getByLabel('Customer reference').fill('B browser order')
  await page.getByLabel('Sales channel').selectOption('online')
  await page.getByLabel('SKU').fill('B-browser-item')
  await page.getByLabel('Quantity').fill('2')
  await page.getByLabel('Unit price (GBP)').fill('1.25')
  const creation = page.waitForResponse((response) => response.request().method() === 'POST'
    && response.url().endsWith('/api/orders'))
  await page.getByRole('button', { name: 'Create order' }).click()
  const created = await creation
  assert.equal(created.status(), 201)
  const order = await created.json()
  assert.equal(order.tenant_id, 'synthetic-tenant-b')
  assert.equal(created.headers().location, `/api/orders/${order.id}`)
  const detail = await context.request.get(new URL(created.headers().location, origin).href)
  assert.equal(detail.status(), 200)
  assert.deepEqual(await detail.json(), order)
  assert.equal('tenant_id' in created.request().postDataJSON(), false)
  await page.getByRole('rowheader', { name: 'B browser order', exact: true }).waitFor()

  await logout()
  await login('viewer-a')
  await page.getByRole('rowheader', { name: 'A-only-1', exact: true }).first().waitFor()
  assert.equal(await page.getByRole('button', { name: 'Create order' }).count(), 0)
  assert.equal(await page.getByText('B-only-1', { exact: true }).count(), 0)
  assert.equal(await page.getByText('B browser order', { exact: true }).count(), 0)
  console.log('Isolated HTTPS browser acceptance passed')
} finally {
  await browser.close()
}
