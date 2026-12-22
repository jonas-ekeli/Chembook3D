import { useEffect, useRef, useState, type ReactNode } from 'react'

/** The windows open now, the top one last. Escape and Tab go to that one only (D323c, D330a). */
const open: { close: () => void; box: HTMLElement; above: boolean }[] = []

const CONTROLS = 'a[href], button, input, select, textarea, summary, iframe, [tabindex]'
const TEXT_FIELDS =
  'textarea, input:not([type]), input[type="text"], input[type="search"], input[type="number"], input[type="password"], input[type="url"]'

/** What Tab stops at in `box`, in order. Of a set of radio buttons only the chosen one. */
function stops(box: HTMLElement): HTMLElement[] {
  const all = [...box.querySelectorAll<HTMLElement>(CONTROLS)].filter(
    (el) => el.tabIndex >= 0 && !el.matches(':disabled') && el.checkVisibility({ visibilityProperty: true }),
  )
  const isRadio = (el: HTMLElement) => el instanceof HTMLInputElement && el.type === 'radio' && el.name !== ''
  const chosen = new Set(all.filter((el) => isRadio(el) && (el as HTMLInputElement).checked).map((el) => (el as HTMLInputElement).name))
  return all.filter((el) => !isRadio(el) || (el as HTMLInputElement).checked || !chosen.has((el as HTMLInputElement).name))
}

/** Where the focus starts: Cancel where the other button deletes something, else a text field
 * that comes first, else the window itself. A window that opens by itself (`above`) never
 * starts on a button: a key pressed for something else must not answer it. */
function firstStop(box: HTMLElement, above: boolean): HTMLElement {
  if (above) return box
  const all = stops(box)
  if (box.querySelector('.modal-actions .danger'))
    return all.find((el) => el.closest('.modal-actions') && !el.matches('.danger')) ?? box
  return all[0]?.matches(TEXT_FIELDS) ? all[0] : box
}

// One listener for all of them: with one each, closing the top window could make the next one
// the top before its own listener had seen the same key press.
function onKey(event: KeyboardEvent) {
  const top = open.at(-1)
  if (!top || event.defaultPrevented) return
  if (event.key === 'Escape') top.close()
  else if (event.key === 'Tab') {
    // Tab stays in the window: from its last control to the first, and back into it from outside.
    const all = stops(top.box)
    const at = document.activeElement
    const inside = top.box.contains(at)
    const edge = event.shiftKey ? at === all[0] || at === top.box : at === all.at(-1)
    if (inside && !edge && all.length) return
    event.preventDefault()
    ;(all.at(event.shiftKey ? -1 : 0) ?? top.box).focus()
  }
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
  /** Said at the left of the buttons. */
  note?: ReactNode
  /** Over every other window, also one opened later: a question that expires (D323b). */
  above?: boolean
}) {
  const box = useRef<HTMLDivElement>(null)
  // Read while rendering: a field with autoFocus has the focus before any effect runs.
  const [opener] = useState(() => document.activeElement)
  const close = useRef(onClose)
  useEffect(() => {
    close.current = onClose
  })
  useEffect(() => {
    const entry = { close: () => close.current(), box: box.current!, above }
    const at = above ? -1 : open.findIndex((other) => other.above)
    open.splice(at < 0 ? open.length : at, 0, entry)
    window.addEventListener('keydown', onKey)
    return () => {
      open.splice(open.indexOf(entry), 1)
      if (!open.length) window.removeEventListener('keydown', onKey)
    }
  }, [above])
  // D330a: the focus moves into the window, and back to where it was once the window closes.
  useEffect(() => {
    const el = box.current!
    const now = document.activeElement
    const before = opener?.isConnected ? opener : now // the opener can be a menu entry, gone by now
    const typing = above && now?.matches(TEXT_FIELDS) // a question that opens by itself waits
    if (!el.contains(now) && !typing) firstStop(el, above).focus({ preventScroll: true })
    return () => {
      const last = document.activeElement
      const lost = !last || last === document.body || el.contains(last)
      if (lost && before instanceof HTMLElement && before.isConnected) before.focus({ preventScroll: true })
    }
  }, [above, opener])

  return (
    <div className={above ? 'modal-backdrop above' : 'modal-backdrop'} onMouseDown={onClose}>
      <div
        ref={box}
        tabIndex={-1}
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
          {note && <div className="modal-note">{note}</div>}
          {actions}
        </div>
      </div>
    </div>
  )
}
