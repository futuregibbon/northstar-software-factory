import { createOrder, OrderSalesChannelError, OrdersHttpError } from '../api/orders.ts'
import { emptyDraft } from './orderDraft.ts'
import type { OrderDraft } from './orderDraft.ts'
import type { OrderCreate, OrderResponse } from '../api/orders.ts'

export type SubmissionResult =
  | { status: 'created'; order: OrderResponse }
  | { status: 'rejected' | 'expired' }
  | { status: 'invalid-channel' }
  | { status: 'unknown' }

export function makeOrderSubmission(create: typeof createOrder = createOrder) {
  let inFlight = false

  return {
    start(order: OrderCreate, signal: AbortSignal): Promise<SubmissionResult> | undefined {
      if (inFlight || signal.aborted) return
      inFlight = true
      return submit(order, signal)
    },
  }

  async function submit(order: OrderCreate, signal: AbortSignal): Promise<SubmissionResult> {
    try {
      return { status: 'created', order: await create(order, { signal }) }
    } catch (error) {
      if (error instanceof OrdersHttpError && error.status === 401) return { status: 'expired' }
      if (error instanceof OrderSalesChannelError) return { status: 'invalid-channel' }
      return error instanceof OrdersHttpError && error.status === 422
        ? { status: 'rejected' }
        : { status: 'unknown' }
    } finally {
      inFlight = false
    }
  }
}

export function draftAfterSubmission(draft: OrderDraft, result: SubmissionResult): OrderDraft {
  return result.status === 'created' ? emptyDraft() : draft
}
