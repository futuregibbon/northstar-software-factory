import { OrderCreateForm } from './orders/OrderCreateForm'
import { OrdersTable } from './orders/OrdersTable'
import { pageLimit } from './orders/ordersPage.ts'
import { useOrdersPage } from './orders/useOrdersPage.ts'
import './orders/orders.css'

export default function App() {
  const { state, offset, navigation, navigate, refreshFirst, retry } = useOrdersPage()

  return (
    <main>
      <h1>Northstar Commerce — Orders Dashboard</h1>
      <p role="status">
        {state.status === 'loading' && 'Loading orders…'}
        {state.status === 'empty' && (offset === 0 ? 'No orders found.' : 'No orders on this page.')}
        {state.status === 'ready' && `Showing ${state.page.items.length} ${state.page.items.length === 1 ? 'order' : 'orders'} on this page.`}
      </p>

      {state.status === 'error' && (
        <>
          <p role="alert">{state.message}</p>
          <button type="button" onClick={retry}>Retry</button>
        </>
      )}

      {state.status === 'ready' && (
        <div className="orders-table-scroll" role="region" aria-label="Orders table" tabIndex={0}>
          <OrdersTable orders={state.page.items} />
        </div>
      )}

      <nav className="orders-pagination" aria-label="Orders pagination">
        <button
          type="button"
          disabled={navigation.previous === null}
          onClick={() => { if (navigation.previous !== null) navigate(navigation.previous) }}
        >
          Previous
        </button>
        <span>Page {Math.floor(offset / pageLimit) + 1}</span>
        <button
          type="button"
          disabled={navigation.next === null}
          onClick={() => { if (navigation.next !== null) navigate(navigation.next) }}
        >
          Next
        </button>
      </nav>
      <OrderCreateForm onCreated={refreshFirst} onCheckOrders={refreshFirst} />
    </main>
  )
}
