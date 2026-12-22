import { useEffect, useLayoutEffect, useRef, useState } from 'react'

/** A colour field that shows the colour while it is picked and saves it once, when the picking
 * ends: the DOM's `change`. React's `onChange` is the DOM's `input`, sent on every move in the
 * picker, so saving there floods the history (D330). `onSave` resolving to false (the save
 * failed) puts the stored colour back. */
export function ColourInput({
  label,
  value,
  onSave,
}: {
  label: string
  value: string
  onSave: (colour: string) => void | Promise<boolean>
}) {
  const input = useRef<HTMLInputElement>(null)
  // The colour picked and not yet the stored one; null shows `value`.
  const [draft, setDraft] = useState<string | null>(null)
  const [seen, setSeen] = useState(value)
  if (value !== seen) {
    setSeen(value)
    setDraft(null)
  }
  const unsaved = useRef<string | null>(null)
  const save = useRef(onSave)
  useLayoutEffect(() => {
    save.current = onSave
  })
  useEffect(() => {
    const element = input.current!
    const commit = () => {
      const colour = unsaved.current
      if (colour === null) return
      unsaved.current = null
      void Promise.resolve(save.current(colour)).then((saved) => {
        if (saved === false) setDraft((now) => (now === colour ? null : now))
      })
    }
    element.addEventListener('change', commit)
    return () => {
      element.removeEventListener('change', commit)
      commit() // closed while picking: what was picked is still saved
    }
  }, [])
  return (
    <input
      ref={input}
      type="color"
      aria-label={label}
      value={draft ?? value}
      onChange={(event) => {
        unsaved.current = event.target.value
        setDraft(event.target.value)
      }}
    />
  )
}
