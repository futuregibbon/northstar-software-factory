import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { createOrder, listOrders, OrdersHttpError } from '../src/api/orders.ts'

const server = new URL(process.env.NORTHSTAR_TEST_ORIGIN)
assert.match(server.origin, /^https?:\/\/127\.0\.0\.1:\d+$/)
assert.equal(server.href, `${server.origin}/`)

const nativeFetch = globalThis.fetch
const mode = process.env.NORTHSTAR_TEST_DATABASE
assert.ok(mode === 'fresh' || mode === 'legacy')

const testAuth = process.env.NORTHSTAR_TEST_AUTH_FILE
const authenticated = Boolean(testAuth)
assert.equal(server.protocol, authenticated ? 'https:' : 'http:')
const sessionHeaders = {}
if (authenticated) {
  const login = await nativeFetch(new URL('/auth/login', server), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: server.origin, 'X-Northstar-Login': '1' },
    body: await readFile(testAuth, 'utf8'),
    redirect: 'error',
  })
  assert.equal(login.status, 204)
  const cookie = login.headers.get('set-cookie')
  assert.ok(cookie && cookie.startsWith('__Host-northstar-session='))
  sessionHeaders.Cookie = cookie.split(';', 1)[0]
  const session = await nativeFetch(new URL('/auth/session', server), { headers: sessionHeaders })
  assert.equal(session.status, 200)
  sessionHeaders['X-CSRF-Token'] = (await session.json()).csrf_token
  sessionHeaders.Origin = server.origin
}

const tenantFields = authenticated ? {} : { tenant_id: 'synthetic-http-tenant' }

async function fetchOrders(input, options) {
  // Node's fetch needs an absolute URL. Accept only the client's orders route.
  if (typeof input !== 'string' || /[#\s]/.test(input)
    || (input !== '/api/orders' && !input.startsWith('/api/orders?'))) {
    throw new TypeError('Expected a relative /api/orders request')
  }
  if (options?.method === 'POST' && (input !== '/api/orders' || options.redirect !== 'error')) {
    throw new TypeError('Expected a POST to /api/orders with redirects disabled')
  }
  if (options?.redirect === 'follow') throw new TypeError('The Orders test adapter cannot follow redirects')
  const target = new URL(input, server)
  target.pathname = '/orders'
  return nativeFetch(target, { ...options, headers: { ...options?.headers, ...sessionHeaders },
    redirect: options?.redirect ?? 'error' })
}

const fixtures = [
  {
    customer_reference: 'synthetic-http-order-a',
    sales_channel: 'online',
    items: [
      { sku: 'SYNTH-A', quantity: 2, unit_price_minor: 1250 },
      { sku: 'SYNTH-B', quantity: 3, unit_price_minor: 450 },
    ],
    total: 3850,
  },
  {
    customer_reference: 'synthetic-http-order-b',
    sales_channel: 'retail',
    items: [{ sku: 'SYNTH-C', quantity: 4, unit_price_minor: 275 }],
    total: 1100,
  },
  {
    customer_reference: 'synthetic-http-order-c',
    sales_channel: 'partner',
    items: [{ sku: 'SYNTH-D', quantity: 1, unit_price_minor: 0 }],
    total: 0,
  },
]

if (mode === 'fresh') test('production Orders clients use the real Orders API over HTTP', async (t) => {
  globalThis.fetch = fetchOrders
  t.after(() => { globalThis.fetch = nativeFetch })

  await t.test('empty database returns the default page', async () => {
    assert.deepEqual(await listOrders(), { items: [], limit: 20, offset: 0, has_more: false, next_cursor: null })
  })

  const expected = new Map()
  let fullPage
  await t.test('POST fixtures round-trip through listOrders', async () => {
    for (const { customer_reference, sales_channel, items, total } of fixtures) {
      const payload = { ...tenantFields, customer_reference, currency: 'GBP', sales_channel, items }
      const created = await createOrder(payload)
      const { id, created_at, total_minor } = created
      assert.deepEqual(created, { ...payload, tenant_id: 'synthetic-http-tenant', id, created_at, total_minor: total })
      assert.equal(total_minor, total, `POST total for ${customer_reference}`)
      assert.equal(expected.has(id), false, 'server assigns distinct IDs')
      expected.set(id, { ...payload, tenant_id: 'synthetic-http-tenant', id, created_at, total_minor: total })
    }

    fullPage = await listOrders()
    assert.equal(fullPage.limit, 20)
    assert.equal(fullPage.offset, 0)
    assert.equal(fullPage.items.length, fixtures.length)
    assert.deepEqual(new Set(fullPage.items.map(({ id }) => id)), new Set(expected.keys()))
    for (const order of fullPage.items) {
      assert.deepEqual(order, expected.get(order.id))
    }
  })

  await t.test('explicit limit and offset select the expected record', async () => {
    assert.ok(fullPage, 'populated page is required for the pagination check')
    const page = await listOrders({ limit: 1, offset: 1 })
    // Keyset cursors exist on the PostgreSQL path only; the SQLite path reports null.
    assert.ok(page.next_cursor === null || typeof page.next_cursor === 'string')
    assert.deepEqual({ ...page, next_cursor: null }, {
      items: fullPage.items.slice(1, 2),
      limit: 1,
      offset: 1,
      has_more: true,
      next_cursor: null,
    })
  })

  await t.test('FastAPI rejects an invalid POST without adding an order', async () => {
    assert.ok(fullPage, 'populated page is required for the rejection check')
    const payload = {
      ...tenantFields,
      customer_reference: 'synthetic-http-rejected',
      currency: 'GBP',
      sales_channel: 'online',
      items: [{ sku: 'SYNTH-INVALID', quantity: 0, unit_price_minor: 1 }],
    }
    await assert.rejects(createOrder(payload), (error) => error instanceof OrdersHttpError && error.status === 422)
    assert.deepEqual(await listOrders(), fullPage)
  })

  await t.test('FastAPI rejects missing, Unknown, and other invalid channels without writing', async () => {
    assert.ok(fullPage, 'populated page is required for the rejection check')
    for (const sales_channel of [undefined, '', 'unknown', 'Unknown', 'Online', 'other']) {
      const response = await fetchOrders('/api/orders', {
        method: 'POST',
        redirect: 'error',
        headers: { 'Content-Type': 'application/json' },
        signal: AbortSignal.timeout(5_000),
        body: JSON.stringify({
          ...tenantFields,
          customer_reference: 'synthetic-http-invalid-channel',
          currency: 'GBP',
          items: [{ sku: 'SYNTH-INVALID-CHANNEL', quantity: 1, unit_price_minor: 1 }],
          sales_channel,
        }),
      })
      assert.equal(response.status, 422)
      assert.deepEqual((await response.json()).detail[0].loc, ['body', 'sales_channel'])
    }
    assert.deepEqual(await listOrders(), fullPage)
  })
})


if (mode === 'legacy') {
  test('listOrders decodes genuine migrated orders over HTTP', async (t) => {
    globalThis.fetch = fetchOrders
    t.after(() => { globalThis.fetch = nativeFetch })
    assert.deepEqual(await listOrders(), {
      limit: 20,
      offset: 0,
      has_more: false,
      next_cursor: null,
      items: [
        {
          id: '10000000-0000-4000-8000-000000000002',
          tenant_id: 'synthetic-legacy-tenant',
          customer_reference: 'synthetic-legacy-b',
          currency: 'GBP',
          sales_channel: 'unknown',
          total_minor: 0,
          created_at: '2026-11-12T10:00:00Z',
          items: [{ sku: 'SYNTH-LEGACY-FREE', quantity: 1, unit_price_minor: 0 }],
        },
        {
          id: '10000000-0000-4000-8000-000000000001',
          tenant_id: 'synthetic-legacy-tenant',
          customer_reference: 'synthetic-legacy-a',
          currency: 'GBP',
          sales_channel: 'unknown',
          total_minor: 2550,
          created_at: '2026-11-11T10:00:00.123456Z',
          items: [
            { sku: 'SYNTH-LEGACY-Z', quantity: 2, unit_price_minor: 1250 },
            { sku: 'SYNTH-LEGACY-A', quantity: 1, unit_price_minor: 50 },
          ],
        },
      ],
    })
  })
}
