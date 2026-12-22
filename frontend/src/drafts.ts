import { useState } from 'react'
import { investigationFolder } from './api'

/** Text typed but not saved yet, kept per record until it is saved or discarded (D323a). `base`
 * is the stored text it was started from, so a change made meanwhile can be told. */
export type Draft = { text: string; base: string }

/** What a save answers: false when it was refused, so the text stays where it was typed. */
export type Saved = Promise<boolean>

const kept = new Map<string, Draft>()

/** A playground's records have their original's ids (D235), so the folder is part of the key.
 * Taken when an editor opens: once the page follows a switch, the folder is another one. */
export const draftKey = (record: string) => `chembook3d.draft:${investigationFolder() ?? ''}:${record}`

export function readDraft(key: string): Draft | null {
  const found = kept.get(key)
  if (found) return found
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? 'null') as Draft | null
  } catch {
    return null
  }
}

/** Kept in the tab's storage too, so that reloading the page does not lose it. */
export function keepDraft(key: string, draft: Draft): void {
  kept.set(key, draft)
  try {
    sessionStorage.setItem(key, JSON.stringify(draft))
  } catch {
    // No storage, or full: it is kept until the page is reloaded.
  }
}

export function dropDraft(key: string): void {
  kept.delete(key)
  try {
    sessionStorage.removeItem(key)
  } catch {
    // Nothing was stored.
  }
}

/** What is still to come of the values sent, once the stored value moves to `arrived`: those
 * sent after it, or none when it is someone else's change. */
export function stillToCome<T>(trail: T[], arrived: string): T[] {
  const at = trail.findLastIndex((sent) => JSON.stringify(sent) === arrived)
  return at >= 0 ? trail.slice(at + 1) : []
}

/** A stored value as it will be once what was sent has arrived: the next change builds on the
 * last one sent, not on a record loaded before it (D323d). */
export function useSent<T>(value: T) {
  const arrived = JSON.stringify(value)
  const [state, setState] = useState<{ over: string; trail: T[] }>({ over: arrived, trail: [] })
  let trail = state.trail
  if (state.over !== arrived) {
    trail = stillToCome(trail, arrived)
    setState({ over: arrived, trail })
  }
  return {
    current: trail.length ? trail[trail.length - 1] : value,
    sent: (next: T) =>
      // Back to the stored value while another one is under way is still to come.
      setState((s) => ({ ...s, trail: !s.trail.length && JSON.stringify(next) === s.over ? [] : [...s.trail, next] })),
    refused: () => setState((s) => ({ ...s, trail: [] })),
  }
}

/** The text of an input that saves on Enter or when it loses focus: once for the two together,
 * and a refused text stays in the field (D323d). */
export function useField(value: string, onCommit: (value: string) => Saved | void) {
  const { current, sent, refused } = useSent(value)
  const [draft, setDraft] = useState<string | null>(null)
  const commit = () => {
    setDraft(null)
    if (draft === null || draft === current) return
    sent(draft)
    void Promise.resolve(onCommit(draft)).then((ok) => {
      if (ok !== false) return
      refused()
      setDraft((typed) => typed ?? draft)
    })
  }
  return { text: draft ?? current, change: setDraft, commit }
}

/** The draft of one text of a record. Mount the editor with the record's id as its key. */
export function useDraft(record: string, stored: string) {
  const [key] = useState(() => draftKey(record))
  const [draft, setDraft] = useState(() => readDraft(key))
  const { current, sent } = useSent(stored)
  const dirty = draft !== null && draft.text !== current
  const discard = () => {
    dropDraft(key)
    setDraft(null)
  }
  return {
    text: draft?.text ?? current,
    /** The stored text, or the one just saved until it arrives. */
    current,
    dirty,
    /** The stored text is no longer the one the draft was started from. */
    overtaken: dirty && draft.base !== current,
    change: (text: string) => {
      if (text === current) return discard()
      const next = { text, base: draft?.base ?? current }
      keepDraft(key, next)
      setDraft(next)
    },
    discard,
    /** `text` was saved. Another editor of the record may have a newer draft by now. */
    saved: (text: string) => {
      if (readDraft(key)?.text === text) dropDraft(key)
      setDraft(null)
      sent(text)
    },
  }
}
