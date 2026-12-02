import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  OrdersCancelledError,
  OrdersHttpError,
  OrdersNetworkError,
  OrdersResponseError,
  OrdersTimeoutError,
} from '../src/api/orders.ts'
import { formatOrderTotal } from '../src/orders/formatOrderTotal.ts'
import {
  changePageRequest,
  getPageNavigation,
  loadOrdersPage,
  pageLimit,
} from '../src/orders/ordersPage.ts'

const order = {
  id: '12345678-1234-4321-8765-123456789abc',
  customer_reference: 'synthetic-customer',
  tenant_id: 'synthetic-tenant',
  currency: 'GBP',
  sales_channel: 'online',
  created_at: '2026-11-28T12:00:00Z',
  items: [{ sku: 'SYNTH-A', quantity: 1, unit_price_minor: 1250 }],
  total_minor: 1250,
}

const firstPage = { items: [order], limit: pageLimit, offset: 0 }
const loading = { status: 'loading' }

function createLoader() {
  const calls = []
  return {
    calls,
    load(options) {
      const deferred = Promise.withResolvers()
      calls.push({ ...options, ...deferred })
      return deferred.promise
    },
  }
}

for (const [label, page, status] of [
  ['populated', firstPage, 'ready'],
  ['empty', { ...firstPage, items: [] }, 'empty'],
]) {
  test(`publishes loading followed by a successful ${label} page`, async (t) => {
    const states = []
    const { calls, load } = createLoader()
    t.after(loadOrdersPage({ offset: 0 }, (state) => states.push(state), load))

    assert.deepEqual(states, [loading])
    assert.equal(calls.length, 1)
    assert.equal(calls[0].limit, pageLimit)
    assert.equal(calls[0].offset, 0)
    assert.ok(calls[0].signal instanceof AbortSignal)
    calls[0].resolve(page)
    await calls[0].promise

    assert.deepEqual(states, [loading, { status, page }])
  })
}

for (const [label, error, message] of [
  ['timeout', new OrdersTimeoutError(), 'The orders request timed out.'],
  ['network failure', new OrdersNetworkError(new TypeError()), 'Could not reach the orders service. Check your connection.'],
  ['HTTP failure', new OrdersHttpError(503), 'The orders service returned HTTP 503.'],
  ['malformed response', new OrdersResponseError('Bad JSON'), 'The orders service returned an unexpected response.'],
]) {
  test(`reports a distinct message for ${label} and does not retry`, async (t) => {
    const states = []
    const { calls, load } = createLoader()
    t.after(loadOrdersPage({ offset: 0 }, (state) => states.push(state), load))
    calls[0].reject(error)
    await assert.rejects(calls[0].promise, (failure) => failure === error)

    assert.deepEqual(states, [loading, { status: 'error', message }])
    assert.equal(calls.length, 1)
  })
}

test('manual retry creates a new request for the same page', async (t) => {
  const request = changePageRequest({ offset: 0 }, { type: 'navigate', offset: pageLimit })
  const states = []
  const { calls, load } = createLoader()
  const publish = (state) => states.push(state)
  const cancel = loadOrdersPage(request, publish, load)
  calls[0].reject(new OrdersTimeoutError())
  await assert.rejects(calls[0].promise, OrdersTimeoutError)
  assert.equal(calls.length, 1)
  assert.equal(states.at(-1).status, 'error')

  const retry = changePageRequest(request, { type: 'retry' })
  assert.notEqual(retry, request)
  cancel()
  t.after(loadOrdersPage(retry, publish, load))

  assert.equal(calls.length, 2)
  assert.equal(calls[0].signal.aborted, true)
  assert.equal(calls[1].offset, pageLimit)
  assert.equal(calls[1].signal.aborted, false)
  assert.deepEqual(states.at(-1), loading)
  const page = { ...firstPage, offset: pageLimit }
  calls[1].resolve(page)
  await calls[1].promise
  assert.deepEqual(states.at(-1), { status: 'ready', page })
})

test('ignores intentional cancellation', async (t) => {
  const states = []
  const { calls, load } = createLoader()
  t.after(loadOrdersPage({ offset: 0 }, (state) => states.push(state), load))

  calls[0].reject(new OrdersCancelledError('cancelled'))
  await assert.rejects(calls[0].promise, OrdersCancelledError)
  assert.deepEqual(states, [loading])
  assert.equal(calls.length, 1)
})

for (const outcome of ['success', 'failure']) {
  test(`cleanup aborts and suppresses an obsolete ${outcome} after a newer request completes`, async (t) => {
    const states = []
    const { calls, load } = createLoader()
    const publish = (state) => states.push(state)
    const request = { offset: 0 }

    const cancel = loadOrdersPage(request, publish, load)
    cancel()
    assert.equal(calls[0].signal.aborted, true)

    const next = changePageRequest(request, { type: 'navigate', offset: pageLimit })
    t.after(loadOrdersPage(next, publish, load))
    const page = { ...firstPage, offset: pageLimit }
    calls[1].resolve(page)
    await calls[1].promise

    if (outcome === 'success') {
      calls[0].resolve(firstPage)
      await calls[0].promise
    } else {
      calls[0].reject(new OrdersNetworkError(new TypeError()))
      await assert.rejects(calls[0].promise, OrdersNetworkError)
    }
    assert.deepEqual(states, [loading, loading, { status: 'ready', page }])
  })
}

test('Strict Mode setup and cleanup can restart the same page safely', async () => {
  const states = []
  const { calls, load } = createLoader()
  const publish = (state) => states.push(state)
  const request = { offset: 0 }

  const firstCleanup = loadOrdersPage(request, publish, load)
  firstCleanup()
  const secondCleanup = loadOrdersPage(request, publish, load)
  assert.equal(calls[0].signal.aborted, true)
  assert.equal(calls[1].signal.aborted, false)
  calls[0].resolve({ ...firstPage, items: [] })
  await calls[0].promise
  calls[1].resolve(firstPage)
  await calls[1].promise
  secondCleanup()
  assert.equal(calls[1].signal.aborted, true)
  assert.deepEqual(states, [loading, loading, { status: 'ready', page: firstPage }])
})

test('unmount cleanup suppresses a pending result without a replacement request', async () => {
  const states = []
  const { calls, load } = createLoader()
  const cleanup = loadOrdersPage({ offset: 0 }, (state) => states.push(state), load)

  cleanup()
  assert.equal(calls[0].signal.aborted, true)
  calls[0].resolve(firstPage)
  await calls[0].promise

  assert.deepEqual(states, [loading])
  assert.equal(calls.length, 1)
})

test('a full page enables Next and an empty following page still enables Previous', () => {
  const first = { offset: 0 }
  const full = { ...firstPage, items: Array(pageLimit).fill(order) }
  const initial = getPageNavigation(first, { status: 'ready', page: full })
  assert.deepEqual(initial, { previous: null, next: pageLimit })

  const second = changePageRequest(first, { type: 'navigate', offset: initial.next })
  assert.deepEqual(getPageNavigation(second, loading), { previous: null, next: null })
  const empty = { ...firstPage, offset: second.offset, items: [] }
  const navigation = getPageNavigation(second, { status: 'empty', page: empty })
  assert.deepEqual(navigation, { previous: 0, next: null })
  assert.deepEqual(changePageRequest(second, { type: 'navigate', offset: navigation.previous }), first)
})

test('short pages and unsafe next offsets disable Next', () => {
  assert.deepEqual(getPageNavigation({ offset: 0 }, { status: 'ready', page: firstPage }), {
    previous: null, next: null,
  })
  const offset = Number.MAX_SAFE_INTEGER
  const full = { ...firstPage, offset, items: Array(pageLimit).fill(order) }
  assert.deepEqual(getPageNavigation({ offset }, { status: 'ready', page: full }), {
    previous: offset - pageLimit, next: null,
  })
})

test('a failed later page leaves Previous available', () => {
  assert.deepEqual(getPageNavigation({ offset: pageLimit }, { status: 'error', message: 'Unavailable' }), {
    previous: 0, next: null,
  })
})

test('formats GBP from minor units without rounding away pennies', () => {
  assert.equal(formatOrderTotal(0), '£0.00')
  assert.equal(formatOrderTotal(1), '£0.01')
  assert.equal(formatOrderTotal(123_450), '£1,234.50')
  assert.equal(formatOrderTotal(Number.MAX_SAFE_INTEGER), '£90,071,992,547,409.91')
})

for (const outcome of ['a successful A page', 'an A session-expired response']) {
  test(`stale ownership suppresses ${outcome} delivered after tenant B is ready`, async (t) => {
    const { calls, load } = createLoader()
    const states = []
    const expirations = []
    const publish = (state) => states.push(state)
    const cancelA = loadOrdersPage({ offset: 0 }, publish, load, () => expirations.push('A'))
    cancelA()
    assert.equal(calls[0].signal.aborted, true)

    // The loader deliberately ignores AbortSignal and still settles tenant A's promise.
    const bPage = { ...firstPage, items: [{ ...order, tenant_id: 'tenant-b', customer_reference: 'B-only' }] }
    t.after(loadOrdersPage({ offset: 0 }, publish, load, () => expirations.push('B')))
    calls[1].resolve(bPage)
    await calls[1].promise

    if (outcome === 'a successful A page') {
      const aPage = { ...firstPage, items: [{ ...order, tenant_id: 'tenant-a', customer_reference: 'A-only' }] }
      calls[0].resolve(aPage)
      assert.deepEqual(await calls[0].promise, aPage)
    } else {
      const expired = new OrdersHttpError(401)
      calls[0].reject(expired)
      await assert.rejects(calls[0].promise, (error) => error === expired)
    }
    assert.deepEqual(states, [loading, loading, { status: 'ready', page: bPage }])
    assert.deepEqual(expirations, [])
  })
}
