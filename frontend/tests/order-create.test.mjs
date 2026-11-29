import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createOrder, OrdersResponseError, OrdersTimeoutError } from '../src/api/orders.ts'
import { emptyDraft, parseGbpMinor, validateDraft } from '../src/orders/orderDraft.ts'
import { draftAfterSubmission, makeOrderSubmission } from '../src/orders/orderSubmission.ts'
import { changePageRequest, loadOrdersPage } from '../src/orders/ordersPage.ts'

const draft = {
  tenant: ' synthetic-tenant ',
  reference: ' synthetic-reference ',
  salesChannel: 'online',
  items: [{ id: 0, sku: ' SYNTH-A ', quantity: '2', price: '0.29' }],
}
const payload = {
  tenant_id: 'synthetic-tenant',
  customer_reference: 'synthetic-reference',
  currency: 'GBP',
  sales_channel: 'online',
  items: [{ sku: 'SYNTH-A', quantity: 2, unit_price_minor: 29 }],
}
const created = {
  ...payload,
  id: '12345678-1234-4321-8765-123456789abc',
  created_at: '2026-11-29T12:00:00Z',
  total_minor: 58,
}

test('valid draft produces the FastAPI payload without server-owned fields', () => {
  assert.deepEqual(validateDraft(draft), { errors: {}, order: payload })
})

test('accepts backend boundaries for Unicode text, quantity, price, and line count', () => {
  const items = Array.from({ length: 100 }, (_, id) => ({
    id, sku: '😀'.repeat(62) + String(id), quantity: '10000', price: '1000000.00',
  }))
  const { errors, order } = validateDraft({ tenant: '😀'.repeat(100), reference: 'X'.repeat(100), salesChannel: 'online', items })
  assert.deepEqual(errors, {})
  assert.equal(order.items.length, 100)
  assert.equal(order.items[99].quantity, 10_000)
  assert.equal(order.items[99].unit_price_minor, 100_000_000)
})

const invalidDrafts = [
  ['blank tenant', { tenant: '\u0085 \t' }, 'tenant'],
  ['long reference', { reference: 'a'.repeat(101) }, 'reference'],
  ['long tenant', { tenant: '😀'.repeat(101) }, 'tenant'],
  ['missing items', { items: [] }, 'items'],
  ['too many items', { items: Array.from({ length: 101 }, (_, id) => ({ ...draft.items[0], id, sku: String(id) })) }, 'items'],
  ['duplicate trimmed SKU', { items: [...draft.items, { ...draft.items[0], id: 1, sku: 'SYNTH-A' }] }, 'sku-1'],
  ...[
    ['empty SKU', { sku: '' }, 'sku-0'],
    ['long SKU', { sku: 'x'.repeat(65) }, 'sku-0'],
    ['quantity zero', { quantity: '0' }, 'quantity-0'],
    ['quantity too high', { quantity: '10001' }, 'quantity-0'],
    ['fractional quantity', { quantity: '1.5' }, 'quantity-0'],
    ['exponent quantity', { quantity: '1e2' }, 'quantity-0'],
    ['excess pennies', { price: '0.291' }, 'price-0'],
  ].map(([label, item, field]) => [label, { items: [{ ...draft.items[0], ...item }] }, field]),
]

for (const [label, change, field] of invalidDrafts) {
  test(`rejects ${label} before submission`, () => {
    const { errors, order } = validateDraft({ ...draft, ...change })
    assert.equal(order, undefined)
    assert.ok(errors[field])
  })
}

test('SKU matching is case sensitive', () => {
  const result = validateDraft({ ...draft, items: [...draft.items, { ...draft.items[0], id: 1, sku: 'synth-a' }] })
  assert.ok(result.order)
})

for (const [input, expected] of [
  ['0', 0], ['0.01', 1], ['0.29', 29], ['1.1', 110], [' 001.07 ', 107],
  ['999999.99', 99_999_999], ['1000000.00', 100_000_000],
  ['1000000.01', null], ['', null], ['1.234', null], ['1e3', null],
  ['-0.01', null], ['1,000.00', null], ['£1', null],
]) {
  test(`converts GBP input ${JSON.stringify(input)} to ${expected}`, () => {
    assert.equal(parseGbpMinor(input), expected)
  })
}

test('createOrder sends one JSON POST, rejects redirects, and returns the validated 201', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(created, { status: 201 }))
  assert.deepEqual(await createOrder(payload), created)
  assert.equal(fetch.mock.callCount(), 1)
  const [url, options] = fetch.mock.calls[0].arguments
  assert.equal(url, '/api/orders')
  assert.equal(options.method, 'POST')
  assert.equal(options.headers['Content-Type'], 'application/json')
  assert.equal(options.redirect, 'error')
  assert.deepEqual(JSON.parse(options.body), payload)
})

test('duplicate submissions are ignored synchronously and successful creation clears the draft', async (t) => {
  const deferred = Promise.withResolvers()
  const fetch = t.mock.method(globalThis, 'fetch', () => deferred.promise)
  const submission = makeOrderSubmission()
  const signal = new AbortController().signal
  const pending = submission.start(payload, signal)
  assert.equal(submission.start(payload, signal), undefined)
  assert.equal(fetch.mock.callCount(), 1)
  deferred.resolve(Response.json(created, { status: 201 }))
  const result = await pending
  assert.deepEqual(result, { status: 'created', order: created })
  assert.deepEqual(draftAfterSubmission(draft, result), emptyDraft())
  assert.equal(fetch.mock.callCount(), 1)
})

for (const [label, respond, status] of [
  ['HTTP 422 with arbitrary content', () => new Response('<html>invalid</html>', { status: 422 }), 'rejected'],
  ['HTTP 503', () => new Response(null, { status: 503 }), 'unknown'],
  ['HTTP 307', () => Response.redirect('https://example.invalid/orders', 307), 'unknown'],
  ['lost response', () => { throw new TypeError('Connection lost') }, 'unknown'],
  ['lost response body', () => new Response(new ReadableStream({
    start(controller) { controller.error(new TypeError('Body lost')) },
  }), { status: 201 }), 'unknown'],
  ['malformed JSON', () => new Response('{', { status: 201 }), 'unknown'],
  ['wrong success status', () => Response.json(created), 'unknown'],
  ['incorrect response schema', () => Response.json({ ...created, total_minor: '58' }, { status: 201 }), 'unknown'],
]) {
  test(`${label} preserves the draft and never retries`, async (t) => {
    const fetch = t.mock.method(globalThis, 'fetch', async () => respond())
    const result = await makeOrderSubmission().start(payload, new AbortController().signal)
    assert.deepEqual(result, { status })
    assert.strictEqual(draftAfterSubmission(draft, result), draft)
    assert.equal(fetch.mock.callCount(), 1)
  })
}

test('a 200 with a valid body fails createOrder response validation', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => Response.json(created))
  await assert.rejects(createOrder(payload), OrdersResponseError)
})

for (const phase of ['headers', 'body']) {
  test(`POST deadline expires while waiting for ${phase} and leaves the outcome unknown`, async (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const started = Promise.withResolvers()
    const fetch = t.mock.method(globalThis, 'fetch', async (_url, { signal }) => {
      if (phase === 'headers') {
        return new Promise((_, reject) => {
          signal.addEventListener('abort', () => reject(signal.reason), { once: true })
          started.resolve()
        })
      }
      return new Response(new ReadableStream({
        pull(controller) {
          signal.addEventListener('abort', () => controller.error(signal.reason), { once: true })
          started.resolve()
        },
      }, { highWaterMark: 0 }), { status: 201 })
    })
    const pending = makeOrderSubmission().start(payload, new AbortController().signal)
    await started.promise
    t.mock.timers.tick(10_000)
    const result = await pending
    assert.deepEqual(result, { status: 'unknown' })
    assert.strictEqual(draftAfterSubmission(draft, result), draft)
    assert.equal(fetch.mock.callCount(), 1)
    assert.ok(fetch.mock.calls[0].arguments[1].signal.reason instanceof OrdersTimeoutError)
  })
}

test('cancellation after POST dispatch leaves the outcome unknown', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async (_url, { signal }) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true })
  }))
  const caller = new AbortController()
  const pending = makeOrderSubmission().start(payload, caller.signal)
  caller.abort()
  assert.deepEqual(await pending, { status: 'unknown' })
  assert.equal(fetch.mock.callCount(), 1)
})

for (const offset of [0, 20]) {
  test(`confirmed creation at offset ${offset} stays confirmed when the first-page GET fails`, async (t) => {
    const fetch = t.mock.method(globalThis, 'fetch', async (_url, { method }) =>
      method === 'POST' ? Response.json(created, { status: 201 }) : new Response(null, { status: 503 }))
    const result = await makeOrderSubmission().start(payload, new AbortController().signal)
    const current = { offset }
    const pageRequest = changePageRequest(current, { type: 'refresh-first' })
    assert.notStrictEqual(pageRequest, current)
    assert.deepEqual(pageRequest, { offset: 0 })

    async function load(request) {
      const finished = Promise.withResolvers()
      const cleanup = loadOrdersPage(request, (state) => {
        if (state.status !== 'loading') finished.resolve(state)
      })
      try {
        assert.equal((await finished.promise).status, 'error')
      } finally {
        cleanup()
      }
    }

    await load(pageRequest)
    await load(changePageRequest(pageRequest, { type: 'retry' }))
    assert.deepEqual(result, { status: 'created', order: created })
    assert.deepEqual(fetch.mock.calls.map(({ arguments: [url, options] }) =>
      [url, options.method ?? 'GET']), [
      ['/api/orders', 'POST'],
      ['/api/orders?limit=20&offset=0', 'GET'],
      ['/api/orders?limit=20&offset=0', 'GET'],
    ])
  })
}

for (const salesChannel of ['retail', 'partner', 'online']) {
  test(`draft and POST preserve the exact sales channel ${salesChannel}`, async (t) => {
    const expected = { ...payload, sales_channel: salesChannel }
    const response = { ...created, sales_channel: salesChannel }
    const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(response, { status: 201 }))
    const { errors, order } = validateDraft({ ...draft, salesChannel })
    assert.deepEqual(errors, {})
    assert.deepEqual(order, expected)
    assert.deepEqual(await createOrder(order), response)
    assert.equal(fetch.mock.callCount(), 1)
    assert.deepEqual(JSON.parse(fetch.mock.calls[0].arguments[1].body), expected)
  })
}

for (const value of [undefined, '', null, 'unknown', 'Unknown', 'Online', ' online ', 'other', 1]) {
  test(`invalid channel ${JSON.stringify(value)} fails form and client validation without fetching`, async (t) => {
    const fetch = t.mock.method(globalThis, 'fetch')
    const { salesChannel: _unused, ...draftWithoutChannel } = draft
    const { sales_channel: _omitted, ...payloadWithoutChannel } = payload
    const invalidDraft = value === undefined ? draftWithoutChannel : { ...draft, salesChannel: value }
    const invalidPayload = value === undefined ? payloadWithoutChannel : { ...payload, sales_channel: value }
    const { order, errors } = validateDraft(invalidDraft)
    assert.equal(order, undefined)
    assert.ok(errors.salesChannel)
    await assert.rejects(createOrder(invalidPayload), RangeError)
    assert.equal(fetch.mock.callCount(), 0)
  })
}

test('submission identifies a local channel rejection and keeps the draft', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch')
  const result = await makeOrderSubmission().start({ ...payload, sales_channel: 'unknown' }, new AbortController().signal)
  assert.deepEqual(result, { status: 'invalid-channel' })
  assert.strictEqual(draftAfterSubmission(draft, result), draft)
  assert.equal(fetch.mock.callCount(), 0)
})

for (const value of [undefined, 'Unknown', 'other']) {
  test(`invalid channel ${JSON.stringify(value)} in a 201 response leaves the write outcome unknown`, async (t) => {
    const fetch = t.mock.method(globalThis, 'fetch', async () =>
      Response.json({ ...created, sales_channel: value }, { status: 201 }))
    const result = await makeOrderSubmission().start(payload, new AbortController().signal)
    assert.deepEqual(result, { status: 'unknown' })
    assert.strictEqual(draftAfterSubmission(draft, result), draft)
    assert.equal(fetch.mock.callCount(), 1)
  })
}
