import type { SalesChannel } from '../api/orders.ts'

export const salesChannelLabels: Record<SalesChannel, string> = {
  retail: 'Retail',
  partner: 'Partner',
  online: 'Online',
  unknown: 'Unknown',
}
