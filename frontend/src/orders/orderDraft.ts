import { isCreateSalesChannel } from '../api/orders.ts'
import type { OrderCreate } from '../api/orders.ts'

export const maxOrderItems = 100

export interface DraftItem {
  id: number
  sku: string
  quantity: string
  price: string
}

export interface OrderDraft {
  tenant: string
  reference: string
  salesChannel: string
  items: DraftItem[]
}

export function emptyDraft(): OrderDraft {
  return { tenant: '', reference: '', salesChannel: '', items: [emptyItem(0)] }
}

export function emptyItem(id: number): DraftItem {
  return { id, sku: '', quantity: '', price: '' }
}

export function parseGbpMinor(value: string): number | null {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim())
  if (!match) return null
  const digits = match[1] + (match[2] ?? '').padEnd(2, '0')
  const minor = Number(digits)
  return minor <= 100_000_000 ? minor : null
}

export type FieldErrors = Record<string, string>

export function validateDraft(draft: OrderDraft): { errors: FieldErrors; order?: OrderCreate } {
  const errors: FieldErrors = {}
  const tenant = trimOrderText(draft.tenant)
  const reference = trimOrderText(draft.reference)
  if (!validText(tenant, 100)) errors.tenant = 'Enter a tenant ID of 1 to 100 characters.'
  if (!validText(reference, 100)) errors.reference = 'Enter a customer reference of 1 to 100 characters.'
  const { salesChannel } = draft
  const validChannel = isCreateSalesChannel(salesChannel)
  if (!validChannel) errors.salesChannel = 'Select Retail, Partner, or Online.'
  if (draft.items.length < 1 || draft.items.length > maxOrderItems) {
    errors.items = 'Enter between 1 and 100 line items.'
  }

  const skus = new Set<string>()
  const items = draft.items.map(({ id, sku, quantity, price }) => {
    const cleanSku = trimOrderText(sku)
    if (!validText(cleanSku, 64)) errors[`sku-${id}`] = 'Enter a SKU of 1 to 64 characters.'
    else if (skus.has(cleanSku)) errors[`sku-${id}`] = 'Enter a unique SKU for each line item.'
    skus.add(cleanSku)

    const quantityText = quantity.trim()
    const count = Number(quantityText)
    if (!/^\d+$/.test(quantityText) || count < 1 || count > 10_000) {
      errors[`quantity-${id}`] = 'Enter a whole quantity from 1 to 10,000.'
    }
    const minor = parseGbpMinor(price)
    if (minor === null) {
      errors[`price-${id}`] = 'Enter a GBP price from 0 to 1,000,000 with up to two decimal places.'
    }
    return { sku: cleanSku, quantity: count, unit_price_minor: minor ?? 0 }
  })

  if (!validChannel || Object.keys(errors).length > 0) return { errors }
  return { errors, order: { tenant_id: tenant, customer_reference: reference, currency: 'GBP', sales_channel: salesChannel, items } }
}

function validText(value: string, max: number) {
  const length = Array.from(value).length
  return length >= 1 && length <= max
}

function trimOrderText(value: string): string {
  return value.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '')
}
