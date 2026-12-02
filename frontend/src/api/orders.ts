export interface OrderItem {
  sku: string
  quantity: number
  unit_price_minor: number
}

export const createSalesChannels = ['retail', 'partner', 'online'] as const
export type CreateSalesChannel = typeof createSalesChannels[number]
export type SalesChannel = CreateSalesChannel | 'unknown'

export function isCreateSalesChannel(value: unknown): value is CreateSalesChannel {
  return createSalesChannels.some((channel) => channel === value)
}

interface OrderFields {
  customer_reference: string
  currency: 'GBP'
  items: OrderItem[]
}

export interface OrderCreate extends OrderFields {
  sales_channel: CreateSalesChannel
}

export interface OrderResponse extends OrderFields {
  tenant_id: string
  sales_channel: SalesChannel
  id: string
  total_minor: number
  created_at: string
}

export interface OrderListResponse {
  items: OrderResponse[]
  limit: number
  offset: number
}

export class OrderSalesChannelError extends RangeError {}

export class OrdersHttpError extends Error {
  readonly status: number

  constructor(status: number) {
    super(`Orders request failed with HTTP ${status}`)
    this.name = 'OrdersHttpError'
    this.status = status
  }
}

export class OrdersNetworkError extends Error {
  constructor(cause: unknown) {
    super('Could not complete the orders request', { cause })
    this.name = 'OrdersNetworkError'
  }
}

export class OrdersResponseError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options)
    this.name = 'OrdersResponseError'
  }
}

export class OrdersCancelledError extends Error {
  constructor(cause: unknown) {
    super('Orders request was cancelled', { cause })
    this.name = 'OrdersCancelledError'
  }
}

export class OrdersTimeoutError extends Error {
  constructor() {
    super('Orders request exceeded its 10-second deadline')
    this.name = 'OrdersTimeoutError'
  }
}

const requestDeadlineMs = 10_000
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const dateTime = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const monthLengths = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]

function isTimestamp(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const match = dateTime.exec(value)
  if (!match) return false

  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  if (month < 1 || month > 12) return false

  const isLeapYear = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
  const maxDay = month === 2 && isLeapYear ? 29 : monthLengths[month - 1]
  return day >= 1 && day <= maxDay && Number.isFinite(Date.parse(value))
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isIntegerInRange(value: unknown, min: number, max = Number.MAX_SAFE_INTEGER) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max
}

function isOrderItem(value: unknown): value is OrderItem {
  return isRecord(value)
    && typeof value.sku === 'string' && value.sku.length > 0
    && isIntegerInRange(value.quantity, 1, 10_000)
    && isIntegerInRange(value.unit_price_minor, 0, 100_000_000)
}

function isOrder(value: unknown): value is OrderResponse {
  return isRecord(value)
    && typeof value.id === 'string' && uuid.test(value.id)
    && typeof value.tenant_id === 'string' && value.tenant_id.length > 0
    && typeof value.customer_reference === 'string' && value.customer_reference.length > 0
    && value.currency === 'GBP'
    && (isCreateSalesChannel(value.sales_channel) || value.sales_channel === 'unknown')
    && Array.isArray(value.items) && value.items.length >= 1 && value.items.length <= 100
    && value.items.every(isOrderItem)
    && isIntegerInRange(value.total_minor, 0)
    && isTimestamp(value.created_at)
}

function isOrderList(value: unknown): value is OrderListResponse {
  return isRecord(value)
    && isIntegerInRange(value.limit, 1, 100)
    && isIntegerInRange(value.offset, 0)
    && Array.isArray(value.items) && value.items.every(isOrder)
}

export async function listOrders(
  { limit, offset, signal, csrfToken }: {
    limit?: number; offset?: number; signal?: AbortSignal; csrfToken?: string
  } = {},
): Promise<OrderListResponse> {
  if (limit !== undefined && !isIntegerInRange(limit, 1, 100)) {
    throw new RangeError('limit must be an integer from 1 to 100')
  }
  if (offset !== undefined && !isIntegerInRange(offset, 0)) {
    throw new RangeError('offset must be a non-negative safe integer')
  }
  const params = new URLSearchParams()
  if (limit !== undefined) params.set('limit', String(limit))
  if (offset !== undefined) params.set('offset', String(offset))
  const query = params.toString()
  return requestOrders(query ? `/api/orders?${query}` : '/api/orders',
    csrfToken ? { headers: { 'X-CSRF-Token': csrfToken } } : {}, signal, isOrderList)
}

export async function createOrder(order: OrderCreate, { signal, csrfToken }: { signal?: AbortSignal; csrfToken?: string } = {}) {
  if (!isCreateSalesChannel(order.sales_channel)) {
    throw new OrderSalesChannelError('sales_channel must be online, retail, or partner')
  }
  return requestOrders('/api/orders', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(csrfToken && { 'X-CSRF-Token': csrfToken }) },
    body: JSON.stringify(order),
    redirect: 'error',
  }, signal, isOrder, 201)
}

async function requestOrders<T>(
  url: string,
  options: RequestInit,
  signal: AbortSignal | undefined,
  validate: (value: unknown) => value is T,
  expectedStatus?: number,
): Promise<T> {
  if (signal?.aborted) throw new OrdersCancelledError(signal.reason)

  const controller = new AbortController()
  const cancel = () => controller.abort(new OrdersCancelledError(signal?.reason))
  signal?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(() => controller.abort(new OrdersTimeoutError()), requestDeadlineMs)

  try {
    return await readOrders(url, { ...options, signal: controller.signal }, validate, expectedStatus)
  } catch (error) {
    if (controller.signal.aborted) throw controller.signal.reason
    throw error
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

async function readOrders<T>(
  url: string,
  options: RequestInit,
  validate: (value: unknown) => value is T,
  expectedStatus?: number,
): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, { credentials: 'same-origin', redirect: 'error', ...options })
  } catch (cause) {
    throw new OrdersNetworkError(cause)
  }

  if (!response.ok) throw new OrdersHttpError(response.status)
  if (expectedStatus !== undefined && response.status !== expectedStatus) {
    throw new OrdersResponseError(`Expected HTTP ${expectedStatus} for order creation`)
  }

  let data: unknown
  try {
    data = await response.json()
  } catch (cause) {
    if (cause instanceof SyntaxError) {
      throw new OrdersResponseError('Orders response is not valid JSON', { cause })
    }
    throw new OrdersNetworkError(cause)
  }

  if (!validate(data)) {
    throw new OrdersResponseError('Orders response does not match the expected format')
  }
  return data
}
