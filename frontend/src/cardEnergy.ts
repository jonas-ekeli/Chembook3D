import { balanceText, formatDelta, type EnergyView, type Settings } from './api'

/** What the canvas shows of the energy view (FR-CAN-03, FR-CAN-04 energy mode). */
export type CanvasEnergy = {
  view: EnergyView | null
  type: string
  showEdges: boolean
  referenceId: string | null
  settings: Settings | null
}

/** D175: a card's energy, "ΔG" and the number apart. No number is a quiet "—", or a short
 * `missing` note when every card lacks one for the same reason (no reference chosen). */
export type CardEnergy = {
  type: string
  value: string | null
  title: string
  missing?: string
  /** D154, D299: what the calculations behind the node's own value at this level say. */
  issues?: { code: string; message: string }[]
}

/** D299: the warnings of an optimization the node's geometry did not come from (a replaced
 * pre-optimization, one added beside it) are left out of the node's own and said on the values
 * at its level; the card warns with them while that level is shown. */
const LEVEL_WARNINGS = new Set(['W-CONSTRAINED', 'W-GEOM', 'W-TERM', 'W-SPIN'])

/** D299: the warnings of the value shown (`LEVEL_WARNINGS`) that the node's own do not already
 * name, each marked as at the level shown. */
export function levelWarnings(
  own: { code: string; message: string }[],
  energy: CardEnergy | null,
): { code: string; message: string }[] {
  const named = new Set(own.map((w) => w.code))
  return (energy?.issues ?? [])
    .filter((issue) => LEVEL_WARNINGS.has(issue.code) && !named.has(issue.code))
    .map((issue) => ({ code: issue.code, message: `${issue.message} (at the energy level shown)` }))
}

/** D299: the card's warnings, the node's own and then `levelWarnings`, one line each. */
export function cardWarnings(own: { code: string; message: string }[], energy: CardEnergy | null): string[] {
  return [...own, ...levelWarnings(own, energy)].map((w) => `${w.code}: ${w.message}`)
}

/** The ΔX a node or group card shows (D43: from the reference node, never an absolute value;
 * D72: the server balances it with every free species that joined or left between the reference
 * and the node, so it matches the profile along that route). The node panel's stat strip shows
 * the same (D179). Null without an energy view. */
export function cardEnergy(energy: CanvasEnergy | null, id: string): CardEnergy | null {
  if (!energy?.view) return null
  const type = `Δ${energy.type}`
  if (!energy.referenceId) return { type, value: null, title: 'Choose a reference node', missing: 'no reference' }
  if (energy.view.reference_id !== energy.referenceId) return { type, value: '…', title: 'Updating' }
  const own = energy.view.relative[id]
  if (own?.value == null) return { type, value: null, title: `${type} n/a: ${own?.message ?? 'no value'}` }
  const unit = energy.settings?.energy_unit ?? 'kcal/mol'
  const title = own.species.length
    ? `${unit}, balanced with ${balanceText(own.species)}`
    : own.joined
      ? unit
      : `${unit}; not joined to the reference by transitions, so no free species are counted`
  // D299: what the node's own calculations at this level say, then (D249) what the free
  // species' own calculations say, as their nodes' checks are said.
  const check = energy.view.values[id]?.check
  const issues = check ? (check.issues ?? [{ code: check.code, message: check.message }]) : []
  const said = [check?.message, own.check].filter(Boolean).join('; ')
  const checked = said ? `${title}. ⚠ ${said}` : title
  return { type, value: formatDelta(own.value, energy.settings), title: checked, issues }
}

/** A number as shown: a real minus sign (D175). */
export function minus(text: string): string {
  return text.replace(/^-/, '−')
}
