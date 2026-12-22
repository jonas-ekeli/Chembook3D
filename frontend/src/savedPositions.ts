/**
 * Card positions saved from this page that a fetched canvas may not have yet: a canvas asked
 * for before a card's save was in holds its old place, and showing it would make the card jump
 * back. Canvas fetches are numbered in the order they begin.
 */
import type { Canvas } from './api.ts'
import type { Positions } from './tidy.ts'

/** `until`: the last fetch begun before the save was in; null while it is on its way. */
type Moved = { x: number; y: number; until: number | null }

/** The canvas with the cards of `positions` (nodes, groups and boxes) put there. */
export function withPositions(canvas: Canvas, positions: Positions): Canvas {
  const move = <T extends { id: string; pos_x: number; pos_y: number }>(card: T): T => {
    const to = positions[card.id]
    return to ? { ...card, pos_x: to.x, pos_y: to.y } : card
  }
  return {
    ...canvas,
    nodes: canvas.nodes.map(move),
    groups: canvas.groups.map(move),
    sub_investigations: canvas.sub_investigations?.map(move),
  }
}

export class SavedPositions {
  private moved = new Map<string, Moved>()

  /** Remember positions being saved. Call the answer once the save has succeeded or failed,
   * with the number of the last fetch begun by then. */
  record(positions: Positions): (saved: boolean, fetches: number) => void {
    const own = Object.entries(positions).map(([id, { x, y }]) => {
      const entry: Moved = { x, y, until: null }
      this.moved.set(id, entry)
      return [id, entry] as const
    })
    return (saved, fetches) => {
      for (const [id, entry] of own) {
        // Moved again, or cleared, since: this save has nothing left to say about the card.
        if (this.moved.get(id) !== entry) continue
        if (saved) entry.until = fetches
        else this.moved.delete(id) // the next canvas shows where the server has it
      }
    }
  }

  /** The canvas of fetch number `fetch` as it is to be shown. Only ever called with rising
   * numbers, so what a fetch no longer needs is dropped. */
  apply(canvas: Canvas, fetch: number): Canvas {
    for (const [id, { until }] of this.moved) if (until !== null && fetch > until) this.moved.delete(id)
    return this.moved.size ? withPositions(canvas, Object.fromEntries(this.moved)) : canvas
  }

  clear() {
    this.moved.clear()
  }
}
