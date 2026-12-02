import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createOrder, createSalesChannels } from '../api/orders.ts'
import { salesChannelLabels } from './salesChannelLabels.ts'
import { formatOrderTotal } from './formatOrderTotal.ts'
import { emptyDraft, emptyItem, maxOrderItems, validateDraft } from './orderDraft.ts'
import type { DraftItem, FieldErrors } from './orderDraft.ts'
import { draftAfterSubmission, makeOrderSubmission } from './orderSubmission.ts'
import type { SubmissionResult } from './orderSubmission.ts'

type Feedback = SubmissionResult | { status: 'invalid' | 'submitting' }

export function OrderCreateForm({ onCreated, onCheckOrders, csrfToken, onExpired }: {
  onCreated: () => void
  onCheckOrders: () => void
  csrfToken: string
  onExpired: () => void
}) {
  const [draft, setDraft] = useState(emptyDraft)
  const [errors, setErrors] = useState<FieldErrors>({})
  const [feedback, setFeedback] = useState<Feedback>()
  const [unknownOutcome, setUnknownOutcome] = useState(false)
  const [submission] = useState(() => makeOrderSubmission((order, options) =>
    createOrder(order, { ...options, csrfToken })))
  const activeRequest = useRef<AbortController | null>(null)
  const nextItemId = useRef(1)

  useEffect(() => () => { activeRequest.current?.abort() }, [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (activeRequest.current) return

    const { errors, order } = validateDraft(draft)
    setErrors(errors)
    if (!order) {
      setFeedback({ status: 'invalid' })
      return
    }

    const controller = new AbortController()
    const pending = submission.start(order, controller.signal)
    if (!pending) return
    activeRequest.current = controller
    setFeedback({ status: 'submitting' })
    const result = await pending
    activeRequest.current = null
    if (controller.signal.aborted) return

    if (result.status === 'expired') {
      onExpired()
      return
    }
    setDraft((current) => draftAfterSubmission(current, result))
    if (result.status === 'invalid-channel') {
      setErrors({ salesChannel: 'Select Retail, Partner, or Online.' })
      setFeedback({ status: 'invalid' })
      return
    }
    setFeedback(result)
    setUnknownOutcome(result.status === 'unknown')
    if (result.status === 'created') onCreated()
  }

  function changeItem(id: number, field: 'sku' | 'quantity' | 'price', value: string) {
    setDraft((current) => ({
      ...current,
      items: current.items.map((item) => item.id === id ? { ...item, [field]: value } : item),
    }))
  }

  function addItem() {
    const item = emptyItem(nextItemId.current++)
    setDraft((current) => current.items.length >= maxOrderItems
      ? current
      : { ...current, items: [...current.items, item] })
  }

  function removeItem(id: number) {
    setDraft((current) => current.items.length <= 1
      ? current
      : { ...current, items: current.items.filter((item) => item.id !== id) })
  }

  function itemFields(item: DraftItem) {
    return (
      <>
        <OrderField name={`sku-${item.id}`} label="SKU" value={item.sku}
          error={errors[`sku-${item.id}`]} onChange={(value) => changeItem(item.id, 'sku', value)} />
        <OrderField name={`quantity-${item.id}`} label="Quantity" value={item.quantity} inputMode="numeric"
          error={errors[`quantity-${item.id}`]} onChange={(value) => changeItem(item.id, 'quantity', value)} />
        <OrderField name={`price-${item.id}`} label="Unit price (GBP)" value={item.price} inputMode="decimal"
          error={errors[`price-${item.id}`]} onChange={(value) => changeItem(item.id, 'price', value)} />
      </>
    )
  }

  return (
    <form className="order-create" aria-labelledby="create-order-heading" noValidate onSubmit={submit}>
      <h2 id="create-order-heading">Create order</h2>
      <fieldset disabled={feedback?.status === 'submitting'}>
        <legend>Order details</legend>
        <OrderField name="reference" label="Customer reference" value={draft.reference} error={errors.reference}
          onChange={(reference) => setDraft((current) => ({ ...current, reference }))} />
        <div className="order-field">
          <label htmlFor="order-create-sales-channel">Sales channel</label>
          <select id="order-create-sales-channel" name="sales_channel" required value={draft.salesChannel}
            aria-invalid={Boolean(errors.salesChannel)}
            aria-describedby={errors.salesChannel ? 'order-create-sales-channel-error' : undefined}
            onChange={(event) => {
              const salesChannel = event.currentTarget.value
              setDraft((current) => ({ ...current, salesChannel }))
            }}>
            <option value="" disabled>Select a sales channel</option>
            {createSalesChannels.map((channel) => <option key={channel} value={channel}>{salesChannelLabels[channel]}</option>)}
          </select>
          {errors.salesChannel && (
            <span id="order-create-sales-channel-error" className="order-error">{errors.salesChannel}</span>
          )}
        </div>
        <p>Currency: GBP</p>
        {errors.items && <p className="order-error">{errors.items}</p>}
        {draft.items.map((item, index) => (
          <fieldset key={item.id} className="order-item">
            <legend>Line item {index + 1}</legend>
            {itemFields(item)}
            <button type="button" disabled={draft.items.length === 1} onClick={() => removeItem(item.id)}>
              Remove line item {index + 1}
            </button>
          </fieldset>
        ))}
        <div className="order-create-actions">
          <button type="button" disabled={draft.items.length >= maxOrderItems} onClick={addItem}>
            Add line item
          </button>
          <button type="submit">Create order</button>
        </div>
      </fieldset>

      <div role="status">
        {feedback?.status === 'submitting' && 'Creating order…'}
        {feedback?.status === 'created'
          && `Order ${feedback.order.id} created. Sales channel ${salesChannelLabels[feedback.order.sales_channel]}. Total ${formatOrderTotal(feedback.order.total_minor)}.`}
      </div>
      <div role="alert" className="order-error">
        {feedback?.status === 'invalid' && 'Correct the highlighted fields and submit again.'}
        {feedback?.status === 'rejected' && 'The server rejected the order. Review the entered details before submitting again.'}
      </div>
      <div role="alert" className="order-error">
        {unknownOutcome && (
          <strong>The order may have been created. Check the orders list for this order before submitting again.</strong>
        )}
      </div>
      {unknownOutcome && (
        <button type="button" disabled={feedback?.status === 'submitting'} onClick={onCheckOrders}>
          Refresh orders list
        </button>
      )}
    </form>
  )
}

function OrderField({ name, label, value, inputMode, error, onChange }: {
  name: string
  label: string
  value: string
  inputMode?: 'numeric' | 'decimal'
  error?: string
  onChange: (value: string) => void
}) {
  const id = `order-create-${name}`
  const errorId = `${id}-error`
  return (
    <div className="order-field">
      <label htmlFor={id}>{label}</label>
      <input id={id} name={name} value={value} inputMode={inputMode} required
        aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined}
        onChange={(event) => onChange(event.currentTarget.value)} />
      {error && <span id={errorId} className="order-error">{error}</span>}
    </div>
  )
}
