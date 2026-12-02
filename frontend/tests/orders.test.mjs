import assert from 'node:assert/strict'
import { getEventListeners } from 'node:events'
import { test } from 'node:test'
import {
  listOrders,
  OrdersCancelledError,
  OrdersHttpError,
  OrdersNetworkError,
  OrdersResponseError,
  OrdersTimeoutError,
} from '../src/api/orders.ts'

const order = {
  id: '12345678-1234-4321-8765-123456789abc',
  tenant_id: 'tenant',
  customer_reference: 'customer',
  currency: 'GBP',
  sales_channel: 'online',
  items: [{ sku: 'SKU-1', quantity: 2, unit_price_minor: 1250 }],
  total_minor: 2500,
  created_at: '2026-11-27T10:00:00.123456Z',
}

test('returns a populated page using the default URL', async (t) => {
  const page = { items: [order], limit: 20, offset: 0 }
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(page))

  assert.deepEqual(await listOrders(), page)
  assert.equal(fetch.mock.callCount(), 1)
  assert.deepEqual(fetch.mock.calls[0].arguments, ['/api/orders', { credentials: 'same-origin', redirect: 'error', signal: new AbortController().signal }])
})

test('sends explicit pagination, including zero offset, and returns an empty page', async (t) => {
  const page = { items: [], limit: 1, offset: 0 }
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(page))

  assert.deepEqual(await listOrders({ limit: 1, offset: 0 }), page)
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    '/api/orders?limit=1&offset=0', { credentials: 'same-origin', redirect: 'error', signal: new AbortController().signal },
  ])
})

test('preserves the HTTP status for a validation error', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: [] }, { status: 422 }))
  await assert.rejects(listOrders({ limit: 1 }), { name: OrdersHttpError.name, status: 422 })
})

test('preserves the HTTP status for a non-JSON error body', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response('<html>Unavailable</html>', { status: 503 }))
  await assert.rejects(listOrders(), { name: OrdersHttpError.name, status: 503 })
})

test('preserves the network failure cause', async (t) => {
  const cause = new TypeError('Failed to fetch')
  t.mock.method(globalThis, 'fetch', async () => { throw cause })
  await assert.rejects(listOrders(), (error) => error instanceof OrdersNetworkError && error.cause === cause)
})

test('reports failure while reading the response body as a network error', async (t) => {
  const cause = new TypeError('Body stream interrupted')
  const body = new ReadableStream({ start(controller) { controller.error(cause) } })
  t.mock.method(globalThis, 'fetch', async () => new Response(body))
  await assert.rejects(listOrders(), (error) => error instanceof OrdersNetworkError && error.cause === cause)
})

test('rejects invalid JSON in a successful response', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response('{'))
  await assert.rejects(listOrders(), OrdersResponseError)
})

test('rejects missing pagination metadata', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => Response.json({ items: [], limit: 20 }))
  await assert.rejects(listOrders(), OrdersResponseError)
})

test('rejects a malformed nested line item', async (t) => {
  const malformedOrder = { ...order, items: [{ ...order.items[0], quantity: '2' }] }
  const page = { items: [malformedOrder], limit: 20, offset: 0 }
  t.mock.method(globalThis, 'fetch', async () => Response.json(page))
  await assert.rejects(listOrders(), OrdersResponseError)
})

const page = { items: [order], limit: 20, offset: 0 }

const malformedOrders = [
  ['malformed UUID', { id: 'not-a-uuid' }],
  ['non-GBP currency', { currency: 'USD' }],
  ['timestamp without timezone', { created_at: '2026-11-27T10:00:00' }],
  ['timestamp with invalid month', { created_at: '2026-13-27T10:00:00Z' }],
  ['timestamp with invalid hour', { created_at: '2026-11-27T25:00:00Z' }],
  ['non-string timestamp', { created_at: 0 }],
  ['non-string tenant', { tenant_id: 1 }],
  ['empty customer reference', { customer_reference: '' }],
  ['empty line items', { items: [] }],
  ['too many line items', { items: Array(101).fill(order.items[0]) }],
  ['null line item', { items: [null] }],
  ['negative total', { total_minor: -1 }],
  ['unsafe total', { total_minor: Number.MAX_SAFE_INTEGER + 1 }],
]

const malformedItems = [
  ['non-string SKU', { sku: 1 }],
  ['empty SKU', { sku: '' }],
  ['zero quantity', { quantity: 0 }],
  ['quantity above maximum', { quantity: 10_001 }],
  ['fractional quantity', { quantity: 1.5 }],
  ['negative unit price', { unit_price_minor: -1 }],
  ['unit price above maximum', { unit_price_minor: 100_000_001 }],
  ['unsafe unit price', { unit_price_minor: Number.MAX_SAFE_INTEGER + 1 }],
  ['non-numeric unit price', { unit_price_minor: '1250' }],
]

const malformedPages = [
  ['null top-level response', null],
  ['array top-level response', []],
  ['primitive top-level response', 'orders'],
  ['non-array page items', { ...page, items: {} }],
  ['non-object order', { ...page, items: [false] }],
  ['zero response limit', { ...page, limit: 0 }],
  ['response limit above maximum', { ...page, limit: 101 }],
  ['non-numeric response limit', { ...page, limit: '20' }],
  ['negative response offset', { ...page, offset: -1 }],
  ['fractional response offset', { ...page, offset: 0.5 }],
  ['unsafe response offset', { ...page, offset: Number.MAX_SAFE_INTEGER + 1 }],
  ...malformedOrders.map(([name, fields]) => [name, { ...page, items: [{ ...order, ...fields }] }]),
  ...malformedItems.map(([name, fields]) => [
    name,
    { ...page, items: [{ ...order, items: [{ ...order.items[0], ...fields }] }] },
  ]),
]

for (const [name, payload] of malformedPages) {
  test(`rejects ${name}`, async (t) => {
    t.mock.method(globalThis, 'fetch', async () => Response.json(payload))
    await assert.rejects(listOrders(), OrdersResponseError)
  })
}

test('rejects impossible calendar dates', async (t) => {
  const impossibleDate = { ...order, created_at: '2026-02-30T10:00:00Z' }
  t.mock.method(globalThis, 'fetch', async () => Response.json({ ...page, items: [impossibleDate] }))
  await assert.rejects(listOrders(), OrdersResponseError)
})

for (const timestamp of [
  '2026-04-30T23:59:59.123456-05:30',
  '2026-01-31T00:00:00.001+01:00',
  '2026-02-28T10:00:00Z',
  '2000-02-29T10:00:00Z',
]) {
  test(`accepts valid calendar boundary ${timestamp}`, async (t) => {
    const payload = { ...page, items: [{ ...order, created_at: timestamp }] }
    t.mock.method(globalThis, 'fetch', async () => Response.json(payload))
    assert.deepEqual(await listOrders(), payload)
  })
}

for (const timestamp of [
  '2026-04-31T23:59:59.123456-05:30',
  '2026-01-00T10:00:00Z',
  '2026-02-29T10:00:00Z',
  '1900-02-29T10:00:00Z',
]) {
  test(`rejects invalid calendar boundary ${timestamp}`, async (t) => {
    const payload = { ...page, items: [{ ...order, created_at: timestamp }] }
    t.mock.method(globalThis, 'fetch', async () => Response.json(payload))
    await assert.rejects(listOrders(), OrdersResponseError)
  })
}

for (const [name, response] of [
  ['HTML', () => new Response('<html>OK</html>', { headers: { 'Content-Type': 'text/html' } })],
  ['an empty body', () => new Response(null, { status: 204 })],
]) {
  test(`rejects successful HTTP responses containing ${name}`, async (t) => {
    t.mock.method(globalThis, 'fetch', async () => response())
    await assert.rejects(listOrders(), (error) =>
      error instanceof OrdersResponseError && error.cause instanceof SyntaxError)
  })
}

test('accepts response and request boundary values', async (t) => {
  const boundaries = {
    items: [
      { ...order, items: [{ sku: 'MIN', quantity: 1, unit_price_minor: 0 }], total_minor: 0 },
      {
        ...order,
        items: Array.from({ length: 100 }, () => ({
          sku: 'MAX', quantity: 10_000, unit_price_minor: 100_000_000,
        })),
        total_minor: Number.MAX_SAFE_INTEGER,
        created_at: '2028-02-29T10:00:00+00:00',
      },
    ],
    limit: 100,
    offset: Number.MAX_SAFE_INTEGER,
  }
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(boundaries))

  assert.deepEqual(await listOrders({ limit: 100, offset: Number.MAX_SAFE_INTEGER }), boundaries)
  assert.equal(fetch.mock.calls[0].arguments[0], '/api/orders?limit=100&offset=9007199254740991')
})

for (const [field, values] of [
  ['limit', [0, 101, 1.5, NaN, Infinity, '20', null]],
  ['offset', [-1, 0.5, Number.MAX_SAFE_INTEGER + 1, NaN, Infinity, '0', null]],
]) {
  for (const value of values) {
    const label = value === null ? 'null' : `${typeof value} ${value}`
    test(`rejects ${field} ${label} before fetching`, async (t) => {
      const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(page))
      await assert.rejects(listOrders({ [field]: value }), { name: 'RangeError', message: new RegExp(field) })
      assert.equal(fetch.mock.callCount(), 0)
    })
  }
}

test('preserves the reason for a pre-aborted request without fetching', async (t) => {
  const cause = new Error('Already cancelled')
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(page))
  await assert.rejects(listOrders({ signal: AbortSignal.abort(cause) }), (error) =>
    error instanceof OrdersCancelledError && error.cause === cause)
  assert.equal(fetch.mock.callCount(), 0)
})

for (const phase of ['before headers', 'during body consumption']) {
  for (const outcome of ['caller cancellation', 'timeout']) {
    test(`reports ${outcome} ${phase}`, async (t) => {
      t.mock.timers.enable({ apis: ['setTimeout'] })
      const caller = new AbortController()
      const cause = new Error('User cancelled')
      let markStarted
      const started = new Promise((resolve) => { markStarted = resolve })
      let sendHeaders
      const headers = new Promise((resolve) => { sendHeaders = resolve })
      const fetch = t.mock.method(globalThis, 'fetch', async (_url, { signal }) => {
        if (phase === 'before headers') {
          return new Promise((_, reject) => {
            signal.addEventListener('abort', () => reject(new Error('Transport aborted')), { once: true })
            markStarted()
          })
        }
        await headers
        const body = new ReadableStream({
          pull(controller) {
            signal.addEventListener('abort', () => controller.error(new Error('Body aborted')), { once: true })
            markStarted()
          },
        }, { highWaterMark: 0 })
        return new Response(body)
      })

      const request = listOrders({ signal: caller.signal })
      const expected = outcome === 'timeout'
        ? (error) => error instanceof OrdersTimeoutError
        : (error) => error instanceof OrdersCancelledError && error.cause === cause
      const rejection = assert.rejects(request, expected)
      t.mock.timers.tick(4_000)
      sendHeaders()
      await started
      t.mock.timers.tick(5_999)
      const transportSignal = fetch.mock.calls[0].arguments[1].signal
      assert.equal(transportSignal.aborted, false)

      if (outcome === 'timeout') {
        t.mock.timers.tick(1)
        caller.abort(cause)
      } else {
        caller.abort(cause)
        t.mock.timers.tick(1)
      }

      await rejection
      assert.equal(fetch.mock.callCount(), 1)
      assert.deepEqual(getEventListeners(caller.signal, 'abort'), [])
    })
  }
}

for (const [outcome, respond, expectedError] of [
  ['success', () => Response.json(page)],
  ['HTTP failure', () => new Response(null, { status: 503 }), OrdersHttpError],
  ['malformed response', () => new Response('{'), OrdersResponseError],
  ['network failure', () => { throw new TypeError('Connection interrupted') }, OrdersNetworkError],
]) {
  test(`cleans up the deadline and cancellation listener after ${outcome}`, async (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const caller = new AbortController()
    const fetch = t.mock.method(globalThis, 'fetch', async () => respond())
    const request = listOrders({ signal: caller.signal })
    if (expectedError) {
      await assert.rejects(request, expectedError)
    } else {
      assert.deepEqual(await request, page)
    }

    const transportSignal = fetch.mock.calls[0].arguments[1].signal
    t.mock.timers.tick(10_000)
    assert.equal(transportSignal.aborted, false)
    caller.abort()
    assert.equal(transportSignal.aborted, false)
  })
}

test('decodes the canonical legacy channel alongside a known channel', async (t) => {
  const legacy = { ...order, sales_channel: 'unknown' }
  const mixed = { ...page, items: [legacy, order] }
  t.mock.method(globalThis, 'fetch', async () => Response.json(mixed))
  assert.deepEqual(await listOrders(), mixed)
})

for (const value of [undefined, '', null, 'Unknown', 'Online', 'other', 1]) {
  test(`rejects invalid list response channel ${JSON.stringify(value)}`, async (t) => {
    const invalid = { ...page, items: [{ ...order, sales_channel: value }] }
    t.mock.method(globalThis, 'fetch', async () => Response.json(invalid))
    await assert.rejects(listOrders(), OrdersResponseError)
  })
}
