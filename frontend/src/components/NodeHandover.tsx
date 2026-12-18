import { useEffect, useState } from 'react'
import { api } from '../api'

// D320b: the node's handover note in its Saga section: the app's facts about its attempts and
// what the agent wrote for the next one. Read only; shown only when there is a note, collapsed
// when it is long.
const LONG = 800

export function NodeHandover({ nodeId, refreshKey }: { nodeId: string; refreshKey?: number }) {
  const [note, setNote] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.nodeHandover(nodeId).then(
      (found) => {
        if (current) setNote(found.note)
      },
      () => {
        if (current) setNote(null)
      },
    )
    return () => {
      current = false
    }
  }, [nodeId, refreshKey])

  if (!note) return null
  return (
    <section aria-label="Saga handover note" className="node-handover" data-testid="node-handover">
      <h3>Saga work</h3>
      <details open={note.length <= LONG}>
        <summary>Handover note</summary>
        <pre>{note}</pre>
      </details>
    </section>
  )
}
