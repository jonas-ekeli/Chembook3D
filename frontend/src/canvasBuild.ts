// D344: a pathway built on the canvas. The energy drawer says which one, the canvas marks its
// steps and arrows and puts "+ Next" and "+ Before" on the cards it can go on to; both read these.
import { DEFAULT_ENERGY_UNIT, formatDelta, type ProfilePoint, type Profiles, type Settings } from './api'
import { minus } from './cardEnergy'

export type BuildSide = 'after' | 'before'
export type BuildWay = { side: BuildSide; id: string; label: string; title: string }
export type CanvasBuild = {
  /** The pathway being built; null while only a node is pointed at. */
  pathway: { colour: string; ids: string[]; transitions: string[]; ways: BuildWay[] } | null
  /** The node whose "Continue with" or "Start before" button is pointed at in the drawer. */
  pointedAt: string | null
}

type Way = { node_id: string; label: string; against?: boolean }
type Growable = { ids: string[]; choices: Way[]; before: Way[] }
/** A way a pathway offers along the arrows, and the pathway it would give. */
export type Offered = { side: BuildSide; id: string; label: string; candidate: string[] }

/** The ways on and in the drawer has buttons for: those drawn against their arrow are in the
 * step's menu only. */
export function offeredWays(path: Growable): Offered[] {
  const along = (ways: Way[], side: BuildSide) =>
    ways
      .filter((way) => !way.against)
      .map((way) => ({
        side,
        id: way.node_id,
        label: way.label,
        candidate: side === 'after' ? [...path.ids, way.node_id] : [way.node_id, ...path.ids],
      }))
  return [...along(path.choices, 'after'), ...along(path.before, 'before')]
}

export const candidateKey = ({ side, candidate }: Pick<Offered, 'side' | 'candidate'>) =>
  JSON.stringify([side, candidate])

/** The point each way's node has on the profile after its click. The server answers for the
 * `candidates` in their order; a pathway may have walked on beyond the node added. */
export function wayPoints(data: Profiles, candidates: Offered[]): Map<string, ProfilePoint> {
  return new Map(
    candidates.flatMap((way, i) => {
      const points = data.candidates?.[i]?.points ?? []
      const point = points[way.side === 'after' ? way.candidate.length - 1 : points.length - way.candidate.length]
      return point ? [[candidateKey(way), point] as const] : []
    }),
  )
}

/** Why a point of a profile has no relative energy. */
export function missingReason(point: ProfilePoint): string {
  if (point.mismatch) return `Not the reference's atoms or charge: ${point.mismatch} (W-COMPARE)`
  const fallback = point.value === null ? 'no value' : 'the reference has no value at this level'
  return point.message ?? point.species_message ?? fallback
}

/** What a way's button says of its energy (the number, "‡" before it for a transition state) and
 * what its tooltip says. */
export type WayEnergy = { ts: boolean; text: string; title: string }

export function wayEnergy(
  point: ProfilePoint,
  type: string,
  reference: string,
  settings: Settings | null,
): WayEnergy {
  const mark = point.is_ts ? '‡ ' : ''
  if (point.relative === null)
    return { ts: point.is_ts, text: 'n/a', title: `${mark}Δ${type} n/a: ${missingReason(point)}` }
  const text = minus(formatDelta(point.relative, settings))
  const unit = settings?.energy_unit ?? DEFAULT_ENERGY_UNIT
  return { ts: point.is_ts, text, title: `${mark}Δ${type} ${text} ${unit} relative to ${reference}` }
}

/** What one card of the canvas shows of the build. */
export type CardMark = { step: boolean; pointed: boolean; ways: BuildWay[] }

/** The marks by card. `drawnAs` says which card stands for a record; a record the canvas does
 * not draw gets none. */
export function cardMarks(build: CanvasBuild, drawnAs: Map<string, string>): Map<string, CardMark> {
  const marks = new Map<string, CardMark>()
  const markOf = (record: string): CardMark | null => {
    const card = drawnAs.get(record)
    if (!card) return null
    const mark = marks.get(card) ?? { step: false, pointed: false, ways: [] }
    marks.set(card, mark)
    return mark
  }
  for (const id of build.pathway?.ids ?? []) {
    const mark = markOf(id)
    if (mark) mark.step = true
  }
  for (const way of build.pathway?.ways ?? []) markOf(way.id)?.ways.push(way)
  const pointed = build.pointedAt && markOf(build.pointedAt)
  if (pointed) pointed.pointed = true
  return marks
}
