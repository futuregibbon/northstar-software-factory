import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { getSession, signIn, signOut } from './api/auth.ts'
import type { Session } from './api/auth.ts'
import { OrderCreateForm } from './orders/OrderCreateForm'
import { OrdersTable } from './orders/OrdersTable'
import { pageLimit } from './orders/ordersPage.ts'
import { useOrdersPage } from './orders/useOrdersPage.ts'
import './orders/orders.css'

export default function App() {
  const [session, setSession] = useState<Session | null>()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const transition = useRef(false)
  const expire = useCallback(() => {
    setSession(null)
    setMessage('Your session ended. Sign in again.')
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void getSession(controller.signal).then((identity) => {
      if (!controller.signal.aborted) setSession(identity)
    }, () => {
      if (!controller.signal.aborted) {
        setSession(null)
        setMessage('Could not check your session.')
      }
    })
    return () => controller.abort()
  }, [])

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (transition.current) return
    transition.current = true
    const form = event.currentTarget
    const data = new FormData(form)
    form.reset()
    setBusy(true)
    setMessage('')
    try {
      const identity = await signIn(String(data.get('login')), String(data.get('password')))
      setSession(identity)
    } catch {
      setMessage('Sign-in failed. Check your credentials or try again shortly.')
    } finally {
      transition.current = false
      setBusy(false)
    }
  }

  async function logout(identity: Session) {
    if (transition.current) return
    transition.current = true
    setSession(null)
    setBusy(true)
    setMessage('')
    try {
      await signOut(identity.csrf_token)
    } catch {
      setMessage('Server sign-out could not be confirmed.')
    } finally {
      transition.current = false
      setBusy(false)
    }
  }

  if (session === undefined) return <main><p role="status">Checking session…</p></main>
  if (!session) return (
    <main>
      <h1>Northstar Commerce</h1>
      <form onSubmit={login}>
        <fieldset disabled={busy}>
          <legend>Sign in</legend>
          <label>Login <input name="login" autoComplete="username" maxLength={64} required /></label>
          <label>Password <input type="password" name="password" autoComplete="current-password" maxLength={256} required /></label>
          <button type="submit">Sign in</button>
        </fieldset>
      </form>
      {message && <p role="alert">{message}</p>}
    </main>
  )
  return <OrdersDashboard key={session.csrf_token} session={session} onExpired={expire}
    onLogout={() => { void logout(session) }} />
}

function OrdersDashboard({ session, onExpired, onLogout }: {
  session: Session
  onExpired: () => void
  onLogout: () => void
}) {
  const { state, offset, navigation, navigate, refreshFirst, retry } = useOrdersPage(session.csrf_token, onExpired)

  return (
    <main>
      <h1>Northstar Commerce — Orders Dashboard</h1>
      <p>Tenant: {session.tenant_id}</p>
      <button type="button" onClick={onLogout}>Sign out</button>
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
      {session.role === 'operator' && <OrderCreateForm onCreated={refreshFirst} onCheckOrders={refreshFirst}
        csrfToken={session.csrf_token} onExpired={onExpired} />}
    </main>
  )
}
