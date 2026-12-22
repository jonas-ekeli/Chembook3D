import { useState } from 'react'

/** A number field in the Settings dialog, saved when it loses focus with a valid new value.
 * It shows the stored value, so a save that failed puts it back, and one stored as another
 * number than was typed says so (D330).
 * D183: the number is right-aligned with its unit inside the field; `label` stays its
 * accessible name (with the unit, as "Temperature (K)"), the row's name being beside it. */
export function NumberSetting({
  label,
  value,
  onSave,
  unit,
  allowZero = false,
}: {
  label: string
  value: number
  /** Resolves to whether it was saved (the dialog says why not). */
  onSave: (value: number) => Promise<boolean>
  unit?: string
  allowZero?: boolean
}) {
  // What is being typed or saved; null while the stored value is shown.
  const [draft, setDraft] = useState<string | null>(null)
  // The number last saved from here, to say when the stored one is another.
  const [sent, setSent] = useState<number | null>(null)
  const text = draft ?? String(value)
  const parsed = Number(text)
  const valid = text.trim() !== '' && Number.isFinite(parsed) && (allowZero ? parsed >= 0 : parsed > 0)
  const commit = () => {
    if (draft === null || !valid) return
    if (parsed === value) return setDraft(null)
    void onSave(parsed).then((saved) => {
      setDraft((now) => (now === draft ? null : now))
      setSent(saved ? parsed : null)
    })
  }
  return (
    <>
      <span className={unit ? 'number-setting with-unit' : 'number-setting'}>
        <input
          aria-label={label}
          inputMode="decimal"
          value={text}
          aria-invalid={!valid}
          onChange={(event) => {
            setDraft(event.target.value)
            setSent(null)
          }}
          onBlur={commit}
        />
        {unit && (
          <span className="unit" aria-hidden="true">
            {unit}
          </span>
        )}
      </span>
      {draft === null && sent !== null && sent !== value && (
        <span className="muted small" role="status">
          Saved as {value}, not {sent}.
        </span>
      )}
    </>
  )
}
