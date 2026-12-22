import { useEffect, useRef, type ReactNode } from 'react'

/** The windows open now, the top one last. Escape goes to that one only (D323c). */
const open: { close: () => void; above: boolean }[] = []

// One listener for all of them: with one each, closing the top window could make the next one
// the top before its own listener had seen the same key press.
function onKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && !event.defaultPrevented) open.at(-1)?.close()
}

export function Modal({
  title,
  onClose,
  children,
  actions,
  wide = false,
  className,
  head,
  note,
  above = false,
}: {
  title: string
  onClose: () => void
  children: ReactNode
  actions: ReactNode
  wide?: boolean
  /** A class of its own, for a dialog laid out apart (Settings, D183). */
  className?: string
  /** Shown beside the title, at the right (Settings' search). */
  head?: ReactNode
  /** A line at the left of the buttons. */
  note?: ReactNode
  /** Over every other window, also one opened later: a question that expires (D323b). */
  above?: boolean
}) {
  const close = useRef(onClose)
  useEffect(() => {
    close.current = onClose
  })
  useEffect(() => {
    const entry = { close: () => close.current(), above }
    const at = above ? -1 : open.findIndex((other) => other.above)
    open.splice(at < 0 ? open.length : at, 0, entry)
    window.addEventListener('keydown', onKey)
    return () => {
      open.splice(open.indexOf(entry), 1)
      if (!open.length) window.removeEventListener('keydown', onKey)
    }
  }, [above])

  return (
    <div className={above ? 'modal-backdrop above' : 'modal-backdrop'} onMouseDown={onClose}>
      <div
        className={['modal', wide && 'wide', className].filter(Boolean).join(' ')}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onMouseDown={(event) => event.stopPropagation()}
      >
        {head ? (
          <div className="modal-head">
            <h2>{title}</h2>
            {head}
          </div>
        ) : (
          <h2>{title}</h2>
        )}
        <div className="modal-body">{children}</div>
        <div className="modal-actions">
          {note && <span className="modal-note">{note}</span>}
          {actions}
        </div>
      </div>
    </div>
  )
}
