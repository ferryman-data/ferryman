import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import Toaster, { type Toast, type ToastKind } from '../components/Toaster'

const AUTO_DISMISS_MS = 4000

interface ToastApi {
  success: (message: string) => void
  error: (message: string) => void
}

const ToastCtx = createContext<ToastApi | null>(null)

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const nextId = useRef(1)
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>())
  // Success toasts whose timer is held: one going on its timer while its Dismiss button had the
  // keyboard's focus took the focus with it, back to the top of the page (#388).
  const held = useRef(new Set<number>())

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id)
    if (timer !== undefined) {
      clearTimeout(timer)
      timers.current.delete(id)
    }
    held.current.delete(id)
    setToasts((list) => list.filter((t) => t.id !== id))
  }, [])

  // While its Dismiss button has the focus, a success toast waits; when the focus leaves, it
  // gets its whole time again. An error has no timer to hold.
  const hold = useCallback(
    (id: number, holding: boolean) => {
      const timer = timers.current.get(id)
      if (holding && timer !== undefined) {
        clearTimeout(timer)
        timers.current.delete(id)
        held.current.add(id)
      } else if (!holding && held.current.delete(id)) {
        timers.current.set(
          id,
          setTimeout(() => dismiss(id), AUTO_DISMISS_MS),
        )
      }
    },
    [dismiss],
  )

  const push = useCallback(
    (kind: ToastKind, message: string) => {
      const id = nextId.current++
      setToasts((list) => [...list, { id, kind, message }])
      // Errors persist until dismissed — a message the user looked away from
      // shouldn't disappear.
      if (kind === 'success') {
        timers.current.set(
          id,
          setTimeout(() => dismiss(id), AUTO_DISMISS_MS),
        )
      }
    },
    [dismiss],
  )

  const api = useMemo<ToastApi>(
    () => ({
      success: (m: string) => push('success', m),
      error: (m: string) => push('error', m),
    }),
    [push],
  )

  useEffect(() => {
    const map = timers.current
    return () => {
      map.forEach(clearTimeout)
      map.clear()
    }
  }, [])

  return (
    <ToastCtx.Provider value={api}>
      {children}
      <Toaster toasts={toasts} onDismiss={dismiss} onHold={hold} />
    </ToastCtx.Provider>
  )
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastCtx)
  if (!ctx) throw new Error('useToast must be used within a ToastProvider')
  return ctx
}
