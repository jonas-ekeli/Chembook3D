import { useState, type ReactNode } from 'react'
import { errorText } from '../util'
import { Modal } from './Modal'

/** Asks before something is deleted. While it is carried out the buttons are off, so a second
 * click does nothing; a refusal is said here, in the window that asked, which stays open (D330b).
 * `action` does the work and `onDone` closes the window (or what it belongs to). */
export function ConfirmDialog({
  title,
  confirm = 'Delete',
  action,
  onDone,
  onClose,
  ready = true,
  children,
}: {
  title: string
  /** The text of the button that does it. */
  confirm?: string
  action: () => Promise<unknown>
  onDone: () => void
  onClose: () => void
  /** False while what would go is still being looked up. */
  ready?: boolean
  children: ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const go = () => {
    setBusy(true)
    setError(null)
    action().then(onDone, (err: unknown) => {
      setBusy(false)
      setError(errorText(err))
    })
  }
  const close = () => {
    if (!busy) onClose()
  }
  return (
    <Modal
      title={title}
      onClose={close}
      actions={
        <>
          <button disabled={busy} onClick={close}>
            Cancel
          </button>
          <button className="danger" disabled={busy || !ready} onClick={go}>
            {confirm}
          </button>
        </>
      }
    >
      {children}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}
