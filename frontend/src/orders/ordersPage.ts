import {
  listOrders,
  OrdersCancelledError,
  OrdersHttpError,
  OrdersNetworkError,
  OrdersResponseError,
  OrdersTimeoutError,
} from '../api/orders.ts'
import type { OrderListResponse } from '../api/orders.ts'

export const pageLimit = 20

export type PageState =
  | { status: 'loading' }
  | { status: 'ready' | 'empty'; page: OrderListResponse }
  | { status: 'error'; message: string }

export interface PageRequest {
  offset: number
}

export type PageAction = { type: 'retry' } | { type: 'refresh-first' } | { type: 'navigate'; offset: number }

export function changePageRequest(current: PageRequest, action: PageAction): PageRequest {
  if (action.type === 'refresh-first') return { offset: 0 }
  if (action.type === 'retry') return { offset: current.offset }
  return action.offset === current.offset ? current : { offset: action.offset }
}

function describeError(error: unknown): string {
  if (error instanceof OrdersTimeoutError) return 'The orders request timed out.'
  if (error instanceof OrdersNetworkError) return 'Could not reach the orders service. Check your connection.'
  if (error instanceof OrdersHttpError) return `The orders service returned HTTP ${error.status}.`
  if (error instanceof OrdersResponseError) return 'The orders service returned an unexpected response.'
  return 'Could not load orders.'
}

export function loadOrdersPage(
  request: PageRequest,
  publish: (state: PageState) => void,
  load: typeof listOrders = listOrders,
  onExpired?: () => void,
): () => void {
  const controller = new AbortController()
  let ownsRequest = true

  publish({ status: 'loading' })
  void load({ limit: pageLimit, offset: request.offset, signal: controller.signal }).then(
    (page) => {
      if (ownsRequest) publish({ status: page.items.length === 0 ? 'empty' : 'ready', page })
    },
    (error: unknown) => {
      if (!ownsRequest || error instanceof OrdersCancelledError) return
      if (error instanceof OrdersHttpError && error.status === 401 && onExpired) {
        onExpired()
      } else {
        publish({ status: 'error', message: describeError(error) })
      }
    },
  )

  return () => {
    ownsRequest = false
    controller.abort()
  }
}

export function getPageNavigation(request: PageRequest, state: PageState) {
  if (state.status === 'loading') return { previous: null, next: null }

  const nextOffset = request.offset + pageLimit
  return {
    previous: request.offset > 0 ? Math.max(0, request.offset - pageLimit) : null,
    next: state.status === 'ready' && state.page.items.length === pageLimit && Number.isSafeInteger(nextOffset)
      ? nextOffset
      : null,
  }
}
