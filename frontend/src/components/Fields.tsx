import { useState } from 'react'
import Markdown from 'react-markdown'
import { useDraft, useField, type Saved } from '../drafts'

/** A text input that saves on Enter or when it loses focus. Its key is its record's id. */
export function TextField({
  label,
  value,
  onCommit,
}: {
  label: string
  value: string
  onCommit: (value: string) => Saved | void
}) {
  const { text, change, commit } = useField(value, onCommit)
  return (
    <label className="field">
      <span>{label}</span>
      <input
        value={text}
        onChange={(event) => change(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === 'Enter') commit()
        }}
      />
    </label>
  )
}

/** A record's notes. Text not saved yet is kept per record (D323a). Its key is the record's id. */
export function Notes({
  record,
  notes,
  onSave,
}: {
  /** The record's id, which its unsaved text is kept under. */
  record: string
  notes: string
  onSave: (notes: string) => Saved
}) {
  const draft = useDraft(`${record}:notes`, notes)
  const [editing, setEditing] = useState(draft.dirty)
  const [saving, setSaving] = useState(false)
  const save = async () => {
    if (draft.dirty) {
      setSaving(true)
      const saved = await onSave(draft.text)
      setSaving(false)
      if (!saved) return
      draft.saved(draft.text)
    }
    setEditing(false)
  }
  return (
    <section aria-label="Notes">
      <div className="section-head">
        <h3>Notes</h3>
        {!editing && <button onClick={() => setEditing(true)}>Edit notes</button>}
      </div>
      {editing ? (
        <>
          <textarea
            aria-label="Notes text"
            rows={6}
            value={draft.text}
            readOnly={saving}
            onChange={(event) => draft.change(event.target.value)}
            placeholder="Free text; Markdown is rendered"
          />
          {draft.overtaken && (
            <div role="note" className="small">
              <p>
                The saved notes changed after you started writing. Save notes replaces them with your text; Cancel keeps
                them.
              </p>
              <details>
                <summary>The saved notes now</summary>
                <div className="markdown">
                  {draft.current.trim() ? <Markdown>{draft.current}</Markdown> : <p className="muted">No notes.</p>}
                </div>
              </details>
            </div>
          )}
          <div className="buttons">
            <button className="primary" disabled={saving} onClick={() => void save()}>
              Save notes
            </button>
            <button
              disabled={saving}
              onClick={() => {
                draft.discard()
                setEditing(false)
              }}
            >
              Cancel
            </button>
            {draft.dirty && <span className="muted small">Not saved yet</span>}
          </div>
        </>
      ) : draft.current.trim() ? (
        <div className="markdown">
          <Markdown>{draft.current}</Markdown>
        </div>
      ) : (
        <p className="muted">No notes.</p>
      )}
    </section>
  )
}
