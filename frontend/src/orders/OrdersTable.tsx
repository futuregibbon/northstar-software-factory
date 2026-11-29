import type { OrderResponse } from '../api/orders.ts'
import { salesChannelLabels } from './salesChannelLabels.ts'
import { formatOrderTotal } from './formatOrderTotal.ts'

export function OrdersTable({ orders }: { orders: OrderResponse[] }) {
  return (
    <table>
      <caption>Orders on this page</caption>
      <thead>
        <tr>
          <th scope="col">Customer reference</th>
          <th scope="col">Order ID</th>
          <th scope="col">Tenant ID</th>
          <th scope="col">Sales channel</th>
          <th scope="col">Created</th>
          <th scope="col">Line items</th>
          <th scope="col">Total (GBP)</th>
        </tr>
      </thead>
      <tbody>
        {orders.map((order) => (
          <tr key={order.id}>
            <th scope="row">{order.customer_reference}</th>
            <td>{order.id}</td>
            <td>{order.tenant_id}</td>
            <td>{salesChannelLabels[order.sales_channel]}</td>
            <td>
              <time dateTime={order.created_at}>{order.created_at.replace('T', ' ').replace(/Z$/, ' UTC')}</time>
            </td>
            <td>{order.items.length}</td>
            <td>{formatOrderTotal(order.total_minor)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
