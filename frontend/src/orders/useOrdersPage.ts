import { listOrders } from '../api/orders.ts'
import { useEffect, useReducer, useState } from 'react'
import { changePageRequest, getPageNavigation, loadOrdersPage } from './ordersPage.ts'
import type { PageRequest, PageState } from './ordersPage.ts'

export function useOrdersPage(csrfToken: string, onExpired: () => void) {
  const [request, dispatch] = useReducer(changePageRequest, { offset: 0 })
  const [result, setResult] = useState<{ request: PageRequest; state: PageState }>()

  useEffect(() => loadOrdersPage(request, (state) => setResult({ request, state }),
    (options) => listOrders({ ...options, csrfToken }), onExpired), [request, csrfToken, onExpired])

  // A navigation or retry renders before its effect runs. Hide the previous result immediately.
  const state: PageState = result?.request === request ? result.state : { status: 'loading' }

  return {
    state,
    offset: request.offset,
    navigation: getPageNavigation(request, state),
    navigate: (offset: number) => dispatch({ type: 'navigate', offset }),
    refreshFirst: () => dispatch({ type: 'refresh-first' }),
    retry: () => dispatch({ type: 'retry' }),
  }
}
