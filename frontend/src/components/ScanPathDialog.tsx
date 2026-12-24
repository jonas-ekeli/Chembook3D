import { useEffect, useMemo, useState } from 'react'
import { api, type LocalJob, type LocalTools, type ScanPathPlan, type ScanPathTsEnd } from '../api'
import { describeMatch } from '../atomMatch'
import { measure, parseXyz } from '../chem'
import { duration } from '../localJobs'
import { AtomMatchReview } from './AtomMatchDialog'
import { SpeciesSection } from './ScanPathSpecies'
import { Modal } from './Modal'
import { errorText } from '../util'

type End = 'start' | 'end'

/** A distance, angle or dihedral between atoms (numbered as in the start), with its value at
 * each end. */
type Coordinate = { atoms: number[]; kind: string; start_value: number; end_value: number }

/** A coordinate held at a TS end, when ticked; `why` says where the suggestion came from. */
type HeldCoordinate = Coordinate & { end: End; ticked: boolean; why: string }
const BY_HAND = 'added by hand' // the `why` of a held coordinate the user typed

/** D119: one of the user's own coordinates to drive, from and to as typed. */
type DrivenCoordinate = Coordinate & { from: string; to: string }

/** D196: a coordinate kept fixed along the whole path, at the value typed. */
type FixedCoordinate = Coordinate & { value: string }

type Atoms = ReturnType<typeof parseXyz>

/** The atoms of the start and of the end, both in the start's numbering. */
type EndAtoms = { start: Atoms; end: Atoms }

type ScanPathTool = NonNullable<LocalTools['scan_path']>
type Method = ScanPathTool['methods'][number]

/** The same angle, between -180° and 180°. */
const wrapDegrees = (degrees: number) => ((((degrees + 180) % 360) + 360) % 360) - 180
/** Where a coordinate ends: a dihedral the short way round from its start value. */
const shortWayEnd = (kind: string, from: number, end: number) => (kind === 'dihedral' ? from + wrapDegrees(end - from) : end)
/** A value as it is filled into a field: three decimals for a distance, one for an angle. */
const fieldText = (kind: string, value: number) => value.toFixed(kind === 'distance' ? 3 : 1)
const unit = (kind: string) => (kind === 'distance' ? 'Å' : '°')
const withUnit = (kind: string, value: number) => `${fieldText(kind, value)} ${unit(kind)}`
/** The number typed in a field; NaN for an empty one, which `Number` would read as 0. */
const typedNumber = (text: string) => (text.trim() === '' ? Number.NaN : Number(text))
/** Whether two atom lists name the same coordinate, which reads the same backwards. */
const sameAtoms = (first: number[], second: number[]) =>
  first.join('-') === second.join('-') || first.join('-') === [...second].reverse().join('-')
/** A coordinate as messages and labels call it, e.g. "distance 1–2". */
const coordinateName = (kind: string, atoms: number[]) => `${kind} ${atoms.join('–')}`
/** The atoms with their elements, e.g. "C1–H2". */
const atomNames = (atoms: number[], startAtoms: Atoms) => atoms.map((atom) => `${startAtoms[atom - 1]?.element ?? ''}${atom}`).join('–')
/** Whether a value is off another by more than `pathtools.py check` allows (0.1 Å or 5°). */
const differsBeyondCheck = (kind: string, first: number, second: number) => {
  if (kind === 'distance') return Math.abs(first - second) > 0.1
  return Math.abs(kind === 'dihedral' ? wrapDegrees(first - second) : first - second) > 5
}

/** The coordinate these atoms make, measured at both ends; null if it cannot be measured. */
function measureAtEnds(atoms: number[], endAtoms: EndAtoms) {
  const start = measure(atoms.map((atom) => endAtoms.start[atom - 1]))
  const end = measure(atoms.map((atom) => endAtoms.end[atom - 1]))
  if (!start || !end) return null
  return { kind: start.kind, start_value: start.value, end_value: end.value }
}

/** The atom numbers typed, or null unless they are 2 to 4 different atoms of the structure. */
function parseAtoms(text: string, atomCount: number): number[] | null {
  const atoms = text
    .split(/[\s,–-]+/)
    .filter(Boolean)
    .map((token) => Number.parseInt(token, 10))
  if (atoms.length < 2 || atoms.length > 4) return null
  if (atoms.some((atom) => !(atom >= 1 && atom <= atomCount))) return null
  if (new Set(atoms).size !== atoms.length) return null
  return atoms
}

const PAIRS_KEY = 'chembook3d.scanPathPairs'
/** D297: on this computer a scan path drives at most this many coordinates of the user's own. */
const MAX_LOCAL = 4

/** D114: hand-fixed atom pairs are offered again the next time the same two nodes are
 * scanned; kept in this browser only. */
function savedPairs(start: string, end: string): [number, number][] {
  try {
    const all = JSON.parse(localStorage.getItem(PAIRS_KEY) ?? '{}') as Record<string, [number, number][]>
    return all[`${start}:${end}`] ?? []
  } catch {
    return []
  }
}

function savePairs(start: string, end: string, pairs: [number, number][]) {
  try {
    const all = JSON.parse(localStorage.getItem(PAIRS_KEY) ?? '{}') as Record<string, [number, number][]>
    if (pairs.length) all[`${start}:${end}`] = pairs
    else delete all[`${start}:${end}`]
    localStorage.setItem(PAIRS_KEY, JSON.stringify(all))
  } catch {
    // storage may be unavailable; the pairs then last as long as the dialog
  }
}

function tsHeading(ts: ScanPathTsEnd): string {
  if (ts.guess) {
    return `“${ts.label}” is a TS guess with no imaginary mode to read: tick the coordinates that make it a TS.`
  }
  return `“${ts.label}” is a TS (imaginary mode ${Math.abs(ts.imaginary ?? 0).toFixed(0)}i cm⁻¹): these are held at its values.`
}

/** A driven row measured again after the atom match changed. A value still at its old default
 * follows the new match; a typed one stays. */
function remeasureDriven(row: DrivenCoordinate, endAtoms: EndAtoms): DrivenCoordinate[] {
  const measured = measureAtEnds(row.atoms, endAtoms)
  if (!measured) return []
  const { start_value, end_value } = measured
  const oldFrom = fieldText(row.kind, row.start_value)
  const oldTo = fieldText(row.kind, shortWayEnd(row.kind, row.start_value, row.end_value))
  const from = row.from === oldFrom ? fieldText(row.kind, start_value) : row.from
  const to = row.to === oldTo ? fieldText(row.kind, shortWayEnd(row.kind, start_value, end_value)) : row.to
  return [{ ...row, start_value, end_value, from, to }]
}

/** As `remeasureDriven`, for a row kept fixed. */
function remeasureFixed(row: FixedCoordinate, endAtoms: EndAtoms): FixedCoordinate[] {
  const measured = measureAtEnds(row.atoms, endAtoms)
  if (!measured) return []
  const { start_value, end_value } = measured
  const value = row.value === fieldText(row.kind, row.start_value) ? fieldText(row.kind, start_value) : row.value
  return [{ ...row, start_value, end_value, value }]
}

/** The held coordinates of a new plan: those it suggests, then the user's own, measured again, at
 * an end that is still a TS. One it now suggests too is listed once, ticked as the user had it. */
function heldAfterPlan(rows: HeldCoordinate[], plan: ScanPathPlan, endAtoms: EndAtoms): HeldCoordinate[] {
  const own = rows.filter((row) => row.why === BY_HAND && plan.ts_ends.some((ts) => ts.end === row.end))
  const isSame = (a: HeldCoordinate, b: HeldCoordinate) => a.end === b.end && sameAtoms(a.atoms, b.atoms)
  const suggested = plan.ts_ends.flatMap((ts) => ts.suggested.map((suggestion) => ({ ...suggestion, end: ts.end })))
  return [
    ...suggested.map((row) => ({ ...row, ticked: own.find((other) => isSame(row, other))?.ticked ?? row.ticked })),
    ...own
      .filter((row) => !suggested.some((other) => isSame(row, other)))
      .flatMap((row) => {
        const measured = measureAtEnds(row.atoms, endAtoms)
        return measured ? [{ ...row, ...measured }] : []
      }),
  ]
}

/** Why these atoms cannot be added to the coordinates to drive, or null if they can. */
function whyNotDrivable(
  name: string,
  atoms: number[],
  others: { held: HeldCoordinate[]; driven: DrivenCoordinate[]; fixed: FixedCoordinate[] },
): string | null {
  if (others.held.some((row) => sameAtoms(row.atoms, atoms))) {
    return `${name} is held at the TS, so it is driven to the other end's value already.`
  }
  if (others.driven.some((row) => sameAtoms(row.atoms, atoms))) return `${name} is listed already.`
  if (others.fixed.some((row) => sameAtoms(row.atoms, atoms))) return `${name} is kept fixed below, so it cannot be driven.`
  return null
}

/** Why these atoms cannot be added to the coordinates kept fixed, or null if they can. */
function whyNotFixable(
  name: string,
  atoms: number[],
  others: { held: HeldCoordinate[]; driven: DrivenCoordinate[]; fixed: FixedCoordinate[]; match: ScanPathPlan['match'] },
): string | null {
  if (others.held.some((row) => sameAtoms(row.atoms, atoms))) {
    return `${name} is held at the TS and driven to the other end's value, so it cannot stay fixed.`
  }
  if (others.driven.some((row) => sameAtoms(row.atoms, atoms))) return `${name} is driven above, so it cannot stay fixed.`
  if ([...others.match.formed, ...others.match.broken].some((pair) => sameAtoms(pair, atoms))) {
    return `${name} forms or breaks along the path, so it cannot stay fixed.`
  }
  if (others.fixed.some((row) => sameAtoms(row.atoms, atoms))) return `${name} is listed already.`
  return null
}

type Driven = { kind: string; atoms: number[]; from: number; to: number }

/** D318b: what the run on this computer drives: the user's own coordinates, else the ones held
 * at a TS and the bonds that form or break, from the start's values to the end's. */
function drivenOnThisComputer(
  plan: ScanPathPlan,
  own: DrivenCoordinate[],
  heldTicked: HeldCoordinate[],
  endAtoms: EndAtoms,
): Driven[] {
  if (own.length) {
    return own.map((row) => ({ kind: row.kind, atoms: row.atoms, from: typedNumber(row.from), to: typedNumber(row.to) }))
  }
  const driven: Driven[] = []
  const add = (kind: string, atoms: number[], from: number, to: number) => {
    const moves = Math.abs(from - to) > 1e-3
    if (moves && !driven.some((other) => sameAtoms(other.atoms, atoms))) driven.push({ kind, atoms, from, to })
  }
  for (const row of heldTicked) add(row.kind, row.atoms, row.start_value, shortWayEnd(row.kind, row.start_value, row.end_value))
  for (const pair of [...plan.match.formed, ...plan.match.broken]) {
    const measured = measureAtEnds(pair, endAtoms)
    if (measured) add('distance', [...pair], measured.start_value, measured.end_value)
  }
  return driven
}

/** Why this scan path cannot run on this computer, or null if it can. */
function localRefusalReason(plan: ScanPathPlan | null, ownCount: number): string | null {
  if (!plan) return null
  if (plan.species) {
    return 'A species joining or leaving cannot run on this computer: both ends need the same atoms, and this edge has a species.'
  }
  if (ownCount > MAX_LOCAL) {
    return `On this computer at most ${MAX_LOCAL} coordinates are driven; this would drive ${ownCount}. Pick up to ${MAX_LOCAL} under Drive these.`
  }
  return null
}

/** The time at most: the downhill run stays as it is, each scan stage scales with the points. */
function secondsAtMost(estimate: NonNullable<Method['estimate']>, pointCount: number): number {
  const total = estimate.strategies.reduce(
    (sum, strategy) =>
      sum + (strategy.strategy === 'downhill' ? strategy.seconds : (strategy.seconds * pointCount) / estimate.points),
    0,
  )
  return Math.min(estimate.budget_s, total)
}

/** The three lists of coordinates, and how they follow the plan. */
function useCoordinateRows() {
  const [held, setHeld] = useState<HeldCoordinate[]>([])
  const [driven, setDriven] = useState<DrivenCoordinate[]>([])
  const [fixed, setFixed] = useState<FixedCoordinate[]>([])

  /** A new plan suggests held coordinates afresh. A fixed pair moves the end's atoms: the
   * user's own rows keep their atoms and are measured again. */
  const followPlan = (plan: ScanPathPlan) => {
    const endAtoms = { start: parseXyz(plan.match.start_xyz), end: parseXyz(plan.match.renumbered_xyz) }
    setHeld((rows) => heldAfterPlan(rows, plan, endAtoms))
    setDriven((rows) => rows.flatMap((row) => remeasureDriven(row, endAtoms)))
    setFixed((rows) => rows.flatMap((row) => remeasureFixed(row, endAtoms)))
  }

  /** The user's own rows are numbered in the start's atoms, so another start drops them. */
  const forgetOwnRows = () => {
    setHeld((rows) => rows.filter((row) => row.why !== BY_HAND))
    setDriven([])
    setFixed([])
  }

  return { held, setHeld, driven, setDriven, fixed, setFixed, followPlan, forgetOwnRows }
}

type CoordinateRows = ReturnType<typeof useCoordinateRows>

/** Which two structures are scanned and how their atoms are matched, and the server's plan for
 * that, asked for again whenever one of these changes. */
function useScanPathPlan(startId: string, endId: string, rows: CoordinateRows) {
  const [ends, setEnds] = useState({ start: startId, end: endId })
  const [members, setMembers] = useState<{ start: string | null; end: string | null }>({ start: null, end: null })
  const [pairs, setPairs] = useState<[number, number][] | null>(null)
  const [clearance, setClearance] = useState(4)
  const [reviewing, setReviewing] = useState<boolean | null>(null)
  const [answer, setAnswer] = useState<{ key: string; plan: ScanPathPlan | null; error: string | null } | null>(null)
  const key = JSON.stringify([ends, members, pairs, clearance])
  const plan = answer?.plan ?? null

  useEffect(() => {
    let cancelled = false
    api
      .scanPathPlan({
        start_id: ends.start,
        end_id: ends.end,
        pairs: pairs ?? undefined,
        start_member_id: members.start,
        end_member_id: members.end,
        clearance,
      })
      .then(
        (result) => {
          if (cancelled) return
          // The first plan of two nodes brings back the pairs fixed the last time.
          const remembered = pairs === null ? savedPairs(result.start.node_id, result.end.node_id) : []
          if (remembered.length) {
            setPairs(remembered)
            return
          }
          setAnswer({ key, plan: result, error: null })
          rows.followPlan(result)
        },
        (err: unknown) => !cancelled && setAnswer({ key, plan: null, error: errorText(err) }),
      )
    return () => {
      cancelled = true
    }
    // `key` stands for the ends, members, pairs and clearance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  const fixPairs = (next: [number, number][]) => {
    if (plan) savePairs(plan.start.node_id, plan.end.node_id, next)
    setPairs(next)
  }

  const swapEnds = () => {
    setEnds({ start: ends.end, end: ends.start })
    setMembers({ start: members.end, end: members.start })
    setPairs(null)
    setReviewing(null)
    rows.forgetOwnRows()
  }

  const pickMember = (which: End, memberId: string) => {
    setMembers({ ...members, [which]: memberId })
    setPairs(null)
    if (which === 'start') rows.forgetOwnRows()
  }

  // The match is opened for review when it is doubtful, until the user says otherwise.
  const review = reviewing ?? (plan ? !plan.match.confident : false)

  return {
    ends,
    members,
    pairs,
    clearance,
    setClearance,
    plan,
    error: answer?.error,
    busy: answer?.key !== key,
    review,
    toggleReview: () => setReviewing(!review),
    fixPairs,
    swapEnds,
    pickMember,
  }
}

function useEndAtoms(plan: ScanPathPlan | null): EndAtoms {
  const start = useMemo(() => (plan ? parseXyz(plan.match.start_xyz) : []), [plan])
  const end = useMemo(() => (plan ? parseXyz(plan.match.renumbered_xyz) : []), [plan])
  return { start, end }
}

/** How the job runs: what this computer offers for a structure of this size, the method picked
 * and the number of points. */
function useJobSettings(atomCount: number) {
  const [tools, setTools] = useState<LocalTools | null>(null)
  const [method, setMethod] = useState<string | null>(null)
  const [points, setPoints] = useState('15')

  useEffect(() => {
    if (!atomCount) return
    let cancelled = false
    api.localTools(atomCount).then(
      (result) => !cancelled && setTools(result),
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [atomCount])

  const scanPath = tools?.scan_path ?? null
  const methods = scanPath?.methods ?? []
  // Unless the user picked one: the default method if it is installed, else the first that is.
  const defaultAvailable = methods.find((option) => option.value === scanPath?.default)?.available
  const suggested = defaultAvailable ? scanPath?.default : methods.find((option) => option.available)?.value
  const methodValue = method ?? suggested ?? scanPath?.default ?? 'gfn2'
  const chosen = methods.find((option) => option.value === methodValue)
  const unavailable = chosen && !chosen.available ? chosen : null
  const pointCount = Number.parseInt(points, 10)
  const maxPoints = scanPath?.max_points ?? 100
  const pointsBad = !(pointCount >= 2 && pointCount <= maxPoints) || String(pointCount) !== points.trim()

  return {
    tools,
    scanPath,
    methods,
    methodValue,
    setMethod,
    chosen,
    unavailable,
    points,
    setPoints,
    pointCount,
    maxPoints,
    pointsBad,
  }
}

type JobSettings = ReturnType<typeof useJobSettings>

/** A field where a coordinate is added by typing its atom numbers, with its error message. */
function useAtomEntry(atomCount: number) {
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)

  /** The atoms typed; null, with the reason shown, if they make no coordinate. */
  const readAtoms = () => {
    const atoms = parseAtoms(text, atomCount)
    if (!atoms) setError(`Give 2 to 4 different atom numbers from 1 to ${atomCount}.`)
    return atoms
  }
  const clear = () => {
    setText('')
    setError(null)
  }

  return { text, setText, error, setError, readAtoms, clear }
}

type AtomEntry = ReturnType<typeof useAtomEntry>

/** The coordinates held at a TS end: the suggested ones and those added by hand. */
function useHeldCoordinates(plan: ScanPathPlan | null, endAtoms: EndAtoms, rows: CoordinateRows) {
  const { held, setHeld } = rows
  const [pickedEnd, setPickedEnd] = useState<End>('end')
  const entry = useAtomEntry(endAtoms.start.length)
  // The end a typed coordinate is held at: the one picked, if it is a TS, else the first TS end
  // (the TS may be the start, and swapping the ends changes which one it is).
  const typedEnd = plan?.ts_ends.some((ts) => ts.end === pickedEnd) ? pickedEnd : (plan?.ts_ends[0]?.end ?? pickedEnd)
  const ticked = held.filter((row) => row.ticked)
  /** TS guesses with nothing ticked yet: the job cannot start until each has a coordinate. */
  const unheldGuesses = plan?.ts_ends.filter((ts) => ts.guess && !ticked.some((row) => row.end === ts.end)) ?? []

  const add = () => {
    const atoms = entry.readAtoms()
    if (!atoms) return
    const measured = measureAtEnds(atoms, endAtoms)
    if (!measured) return
    // A coordinate already listed (in either direction) is ticked rather than listed twice.
    const isListed = (row: HeldCoordinate) => row.end === typedEnd && sameAtoms(row.atoms, atoms)
    if (held.some(isListed)) {
      setHeld(held.map((row) => (isListed(row) ? { ...row, ticked: true } : row)))
    } else {
      setHeld([...held, { end: typedEnd, atoms, ticked: true, why: BY_HAND, ...measured }])
    }
    entry.clear()
  }

  const setTicked = (index: number, value: boolean) =>
    setHeld(held.map((row, i) => (i === index ? { ...row, ticked: value } : row)))

  return { rows: held, ticked, unheldGuesses, typedEnd, setPickedEnd, entry, add, setTicked }
}

type Holding = ReturnType<typeof useHeldCoordinates>

/** The user's own coordinates to drive, and whether to drive them together or one by one. */
function useDrivenCoordinates(endAtoms: EndAtoms, rows: CoordinateRows, heldTicked: HeldCoordinate[]) {
  const { driven, setDriven } = rows
  const [order, setOrder] = useState<'together' | 'staged'>('together')
  const entry = useAtomEntry(endAtoms.start.length)
  const incomplete = driven.find((row) => !Number.isFinite(typedNumber(row.from)) || !Number.isFinite(typedNumber(row.to)))

  const add = () => {
    const atoms = entry.readAtoms()
    if (!atoms) return
    const measured = measureAtEnds(atoms, endAtoms)
    if (!measured) return
    const { kind, start_value, end_value } = measured
    const why = whyNotDrivable(coordinateName(kind, atoms), atoms, { held: heldTicked, driven, fixed: rows.fixed })
    if (why) {
      entry.setError(why)
      return
    }
    const from = fieldText(kind, start_value)
    const to = fieldText(kind, shortWayEnd(kind, start_value, end_value))
    setDriven([...driven, { atoms, ...measured, from, to }])
    entry.clear()
  }

  const change = (index: number, edit: Partial<DrivenCoordinate>) =>
    setDriven(driven.map((row, i) => (i === index ? { ...row, ...edit } : row)))
  const moveUp = (index: number) =>
    setDriven([...driven.slice(0, index - 1), driven[index], driven[index - 1], ...driven.slice(index + 1)])
  const remove = (index: number) => setDriven(driven.filter((_, i) => i !== index))

  return { rows: driven, order, setOrder, entry, incomplete, add, change, moveUp, remove }
}

type Driving = ReturnType<typeof useDrivenCoordinates>

/** D196: the coordinates kept at one value along the whole path, in every strategy. */
function useFixedCoordinates(
  plan: ScanPathPlan | null,
  endAtoms: EndAtoms,
  rows: CoordinateRows,
  heldTicked: HeldCoordinate[],
) {
  const { fixed, setFixed } = rows
  const entry = useAtomEntry(endAtoms.start.length)
  const incomplete = fixed.find((row) => !Number.isFinite(typedNumber(row.value)))

  const add = () => {
    if (!plan) return
    const atoms = entry.readAtoms()
    if (!atoms) return
    const measured = measureAtEnds(atoms, endAtoms)
    if (!measured) return
    const others = { held: heldTicked, driven: rows.driven, fixed, match: plan.match }
    const why = whyNotFixable(coordinateName(measured.kind, atoms), atoms, others)
    if (why) {
      entry.setError(why)
      return
    }
    setFixed([...fixed, { atoms, ...measured, value: fieldText(measured.kind, measured.start_value) }])
    entry.clear()
  }

  const setValue = (index: number, value: string) => setFixed(fixed.map((row, i) => (i === index ? { ...row, value } : row)))
  const remove = (index: number) => setFixed(fixed.filter((_, i) => i !== index))

  return { rows: fixed, entry, incomplete, add, setValue, remove }
}

type Fixing = ReturnType<typeof useFixedCoordinates>

/** Sends the job to this computer, and closes the dialog once it has started. */
function useStartJob(onClose: () => void, onStarted?: (job: LocalJob) => void) {
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const start = (request: Parameters<typeof api.startLocalScanPath>[0]) => {
    setSending(true)
    setError(null)
    api.startLocalScanPath(request).then(
      (job) => {
        setSending(false)
        onStarted?.(job)
        onClose()
      },
      (err: unknown) => {
        setSending(false)
        setError(errorText(err))
      },
    )
  }

  return { sending, error, start }
}

/** What stands in the way of starting, each shown to the user as the Start button's title. */
type StartBlockers = {
  unavailable: Method | null
  localRefusal: string | null
  unheldGuesses: ScanPathTsEnd[]
  incompleteDriven: DrivenCoordinate | undefined
  incompleteFixed: FixedCoordinate | undefined
}

function startTitle({ unavailable, localRefusal, unheldGuesses, incompleteDriven, incompleteFixed }: StartBlockers): string {
  if (unavailable) return unavailable.reason ?? `${unavailable.label} is not available`
  if (localRefusal) return localRefusal
  if (unheldGuesses.length) return `Tick the coordinates that make “${unheldGuesses[0].label}” a TS`
  if (incompleteDriven) return `Give numbers for ${coordinateName(incompleteDriven.kind, incompleteDriven.atoms)}`
  if (incompleteFixed) return `Give a number for ${coordinateName(incompleteFixed.kind, incompleteFixed.atoms)}`
  return 'Start the scan path on this computer (D318)'
}

/** The Start button, disabled while something is missing. */
function StartButton({
  notReady,
  sending,
  blockers,
  onStart,
}: {
  notReady: boolean
  sending: boolean
  blockers: StartBlockers
  onStart: () => void
}) {
  const blocked =
    blockers.unheldGuesses.length > 0 ||
    blockers.incompleteDriven !== undefined ||
    blockers.incompleteFixed !== undefined ||
    blockers.unavailable !== null ||
    blockers.localRefusal !== null
  return (
    <button className="primary" disabled={notReady || sending || blocked} onClick={onStart} title={startTitle(blockers)}>
      {sending ? 'Starting…' : 'Start'}
    </button>
  )
}

/** The method picker, with the reason and a way to Settings when the method is not installed. */
function MethodField({ settings, onSettings }: { settings: JobSettings; onSettings?: () => void }) {
  const { methods, methodValue, chosen, unavailable } = settings
  return (
    <>
      <label className="field">
        <span>Method</span>
        <select aria-label="Method" value={methodValue} onChange={(event) => settings.setMethod(event.target.value)}>
          {methods.map((option) => (
            <option
              key={option.value}
              value={option.value}
              disabled={!option.available}
              title={option.available ? undefined : (option.reason ?? undefined)}
            >
              {option.label}
              {option.available ? '' : ' (not available)'}
            </option>
          ))}
          {!chosen && <option value={methodValue}>{methodValue}</option>}
        </select>
      </label>
      {unavailable && (
        <div className="notice warn" role="status" aria-label="Method not available">
          {unavailable.reason}{' '}
          {onSettings && (
            <button className="small" onClick={onSettings}>
              Open Settings
            </button>
          )}
        </div>
      )}
    </>
  )
}

/** For an end that is a group of structures: which member of it to use. */
function MemberFields({ plan, onPick }: { plan: ScanPathPlan; onPick: (which: End, memberId: string) => void }) {
  return (
    <>
      {(['start', 'end'] as const).map(
        (which) =>
          plan[which].members.length > 1 && (
            <label className="field" key={which}>
              <span>
                {which === 'start' ? 'Start' : 'End'}: member of “{plan[which].group_label}”
              </span>
              <select
                aria-label={`${which === 'start' ? 'Start' : 'End'} member`}
                value={plan[which].node_id}
                onChange={(event) => onPick(which, event.target.value)}
              >
                {plan[which].members.map((member) => (
                  <option key={member.id} value={member.id}>
                    {member.label}
                  </option>
                ))}
              </select>
            </label>
          ),
      )}
    </>
  )
}

/** How the atoms of the two ends are matched, any doubts about it, and the review where pairs
 * can be fixed by hand. */
function AtomMatchSection({
  plan,
  review,
  onToggleReview,
  onFix,
}: {
  plan: ScanPathPlan
  review: boolean
  onToggleReview: () => void
  onFix: (pairs: [number, number][]) => void
}) {
  return (
    <section className="scan-path-section" aria-label="Atom match">
      <p aria-label="Match summary">
        {describeMatch(plan.match)}{' '}
        <button className="small" onClick={onToggleReview}>
          {review ? 'Hide the match' : 'Review'}
        </button>
      </p>
      {plan.warnings.map((warning) => (
        <div key={warning} className="notice warn" role="status" aria-label="Scan path warning">
          {warning}
        </div>
      ))}
      {plan.match.doubts.length > 0 && (
        <div className="notice warn" role="status" aria-label="Doubts">
          Check this match: {plan.match.doubts.join('; ')}.
        </div>
      )}
      {review && (
        <AtomMatchReview
          key={`${plan.match.start_id}:${plan.match.end_id}:${JSON.stringify(plan.match.fixed)}`}
          match={plan.match}
          startName={plan.start.label}
          endName={plan.end.label}
          onFix={onFix}
        />
      )}
    </section>
  )
}

/** The input and Add button for a coordinate, and why the last one typed was not added. */
function AtomEntryFields({
  entry,
  label,
  placeholder,
  buttonLabel,
  onAdd,
}: {
  entry: AtomEntry
  label: string
  placeholder: string
  buttonLabel?: string
  onAdd: () => void
}) {
  return (
    <>
      <input
        aria-label={label}
        placeholder={placeholder}
        value={entry.text}
        onChange={(event) => entry.setText(event.target.value)}
        onKeyDown={(event) => event.key === 'Enter' && onAdd()}
      />
      <button className="small" aria-label={buttonLabel} onClick={onAdd}>
        Add
      </button>
      {entry.error && <span role="alert">{entry.error}</span>}
    </>
  )
}

/** One held coordinate with its tick box and its values at both ends. */
function HeldRow({ row, startAtoms, onTick }: { row: HeldCoordinate; startAtoms: Atoms; onTick: (ticked: boolean) => void }) {
  return (
    <tr>
      <td>
        <input
          type="checkbox"
          aria-label={`Hold ${coordinateName(row.kind, row.atoms)}`}
          checked={row.ticked}
          onChange={(event) => onTick(event.target.checked)}
        />
      </td>
      <td>
        {row.kind} {atomNames(row.atoms, startAtoms)}
      </td>
      <td className="num">{withUnit(row.kind, row.start_value)}</td>
      <td className="num">{withUnit(row.kind, row.end_value)}</td>
      <td className="muted small">{row.why}</td>
    </tr>
  )
}

/** For each end that is a TS, the coordinates that can be held there, and a field to add more. */
function HeldSections({ plan, holding, startAtoms }: { plan: ScanPathPlan; holding: Holding; startAtoms: Atoms }) {
  return (
    <>
      {plan.ts_ends.map((ts) => (
        <section className="scan-path-section" key={ts.end} aria-label={`Held at ${ts.end === 'start' ? 'the start' : 'the end'}`}>
          <p className={ts.guess ? 'notice warn' : undefined}>{tsHeading(ts)}</p>
          <table className="scan-path-held">
            <thead>
              <tr>
                <th>Hold</th>
                <th>Coordinate (start's numbering)</th>
                <th>At “{plan.start.label}”</th>
                <th>At “{plan.end.label}”</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {holding.rows.map((row, i) =>
                row.end === ts.end ? (
                  <HeldRow
                    key={`${row.end}:${row.atoms.join('-')}`}
                    row={row}
                    startAtoms={startAtoms}
                    onTick={(ticked) => holding.setTicked(i, ticked)}
                  />
                ) : null,
              )}
            </tbody>
          </table>
        </section>
      ))}
      {plan.ts_ends.length > 0 && (
        <div className="scan-path-add">
          <span className="small">Hold another coordinate at</span>
          <select aria-label="Held at" value={holding.typedEnd} onChange={(event) => holding.setPickedEnd(event.target.value as End)}>
            {plan.ts_ends.map((ts) => (
              <option key={ts.end} value={ts.end}>
                {ts.label}
              </option>
            ))}
          </select>
          <AtomEntryFields entry={holding.entry} label="Atoms to hold" placeholder="atoms, e.g. 3 7" onAdd={holding.add} />
        </div>
      )}
      {plan.ts_ends.length === 0 && <p className="muted small">Neither end is a TS, so no coordinate is held.</p>}
    </>
  )
}

/** One of the user's coordinates to drive, with its from and to fields. */
function DrivenRow({
  driving,
  row,
  index,
  startAtoms,
}: {
  driving: Driving
  row: DrivenCoordinate
  index: number
  startAtoms: Atoms
}) {
  const name = coordinateName(row.kind, row.atoms)
  const from = typedNumber(row.from)
  const staged = driving.order === 'staged'
  const otherWayRound = () => {
    const to = typedNumber(row.to)
    driving.change(index, { to: fieldText(row.kind, to > from ? to - 360 : to + 360) })
  }
  return (
    <tr aria-label={`Drive ${name}`}>
      <td>
        {staged && `${index + 1}. `}
        {row.kind} {atomNames(row.atoms, startAtoms)}
      </td>
      <td className="num">
        <input
          className="drive-value"
          aria-label={`From ${name}`}
          value={row.from}
          onChange={(event) => driving.change(index, { from: event.target.value })}
        />{' '}
        {unit(row.kind)}
      </td>
      <td className="num">
        <input
          className="drive-value"
          aria-label={`To ${name}`}
          value={row.to}
          onChange={(event) => driving.change(index, { to: event.target.value })}
        />{' '}
        {unit(row.kind)}
      </td>
      <td>
        {row.kind === 'dihedral' && Number.isFinite(from) && Number.isFinite(typedNumber(row.to)) && (
          <button className="small" title="Turn the other way round: xTB scans a dihedral as written, past ±180° too" onClick={otherWayRound}>
            Other way round
          </button>
        )}{' '}
        {staged && index > 0 && (
          <button className="small" aria-label={`Move ${name} up`} onClick={() => driving.moveUp(index)}>
            ↑
          </button>
        )}{' '}
        <button className="small" aria-label={`Remove ${name}`} onClick={() => driving.remove(index)}>
          Remove
        </button>
      </td>
    </tr>
  )
}

/** The coordinates driven with their from and to: the ticked TS ones, then the user's own. */
function DrivenTable({ driving, heldTicked, startAtoms }: { driving: Driving; heldTicked: HeldCoordinate[]; startAtoms: Atoms }) {
  return (
    <table className="scan-path-held">
      <thead>
        <tr>
          <th>Coordinate (start's numbering)</th>
          <th>From</th>
          <th>To</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {heldTicked.map((row) => (
          <tr
            key={`held:${row.end}:${row.atoms.join('-')}`}
            className="held-driven"
            aria-label={`Held ${coordinateName(row.kind, row.atoms)}`}
          >
            <td>
              {row.kind} {atomNames(row.atoms, startAtoms)}
            </td>
            <td className="num">{withUnit(row.kind, row.start_value)}</td>
            <td className="num">{withUnit(row.kind, row.end_value)}</td>
            <td className="small">held at the TS, so driven with these</td>
          </tr>
        ))}
        {driving.rows.map((row, i) => (
          <DrivenRow key={row.atoms.join('-')} driving={driving} row={row} index={i} startAtoms={startAtoms} />
        ))}
      </tbody>
    </table>
  )
}

/** Whether to try all the coordinates at once first, or one stage for each row. */
function DriveOrderChoice({ driving }: { driving: Driving }) {
  return (
    <div className="scan-path-add" role="radiogroup" aria-label="Drive them">
      <label>
        <input type="radio" name="drive-order" checked={driving.order === 'together'} onChange={() => driving.setOrder('together')} /> concerted
        first (all together)
      </label>
      <label>
        <input type="radio" name="drive-order" checked={driving.order === 'staged'} onChange={() => driving.setOrder('staged')} /> staged first
        (one stage per row, in this order)
      </label>
    </div>
  )
}

/** "Drive these": the user's own coordinates, or what is driven when they give none. */
function DriveSection({
  driving,
  heldTicked,
  driven,
  startAtoms,
}: {
  driving: Driving
  heldTicked: HeldCoordinate[]
  driven: Driven[]
  startAtoms: Atoms
}) {
  const ownCount = driving.rows.length
  const summary = driven
    .map((row) => `${row.kind} ${atomNames(row.atoms, startAtoms)} ${withUnit(row.kind, row.from)} → ${withUnit(row.kind, row.to)}`)
    .join('; ')
  return (
    <section className="scan-path-section" aria-label="Drive these">
      <p>
        <strong>Drive these (optional)</strong>{' '}
        <span className="muted small">
          {`Empty, the bonds that form or break and the coordinates held at a TS are driven. Given, yours are driven instead, as given, at most ${MAX_LOCAL}.`}
        </span>
      </p>
      {(ownCount > 0 || heldTicked.length > 0) && (
        <DrivenTable driving={driving} heldTicked={heldTicked} startAtoms={startAtoms} />
      )}
      <div className="scan-path-add">
        <AtomEntryFields
          entry={driving.entry}
          label="Atoms to drive"
          placeholder="atoms, e.g. 2 1 6 3"
          buttonLabel="Add a coordinate to drive"
          onAdd={driving.add}
        />
      </div>
      {ownCount === 0 && driven.length > 0 && (
        <p className="small" aria-label="Driven on this computer">
          Driven:{' '}
          {summary}
        </p>
      )}
      {ownCount + heldTicked.length > 1 && ownCount > 0 && <DriveOrderChoice driving={driving} />}
    </section>
  )
}

/** One coordinate kept fixed, with the value to keep it at. */
function FixedRow({ fixing, row, index, startAtoms }: { fixing: Fixing; row: FixedCoordinate; index: number; startAtoms: Atoms }) {
  const name = coordinateName(row.kind, row.atoms)
  const kept = typedNumber(row.value)
  const offEnd = Number.isFinite(kept) && differsBeyondCheck(row.kind, kept, row.end_value)
  return (
    <tr aria-label={`Constrain ${name}`}>
      <td>
        {row.kind} {atomNames(row.atoms, startAtoms)}
      </td>
      <td className="num">{withUnit(row.kind, row.start_value)}</td>
      <td className="num">{withUnit(row.kind, row.end_value)}</td>
      <td className="num">
        <input
          className="drive-value"
          aria-label={`Keep ${name} at`}
          value={row.value}
          onChange={(event) => fixing.setValue(index, event.target.value)}
        />{' '}
        {unit(row.kind)}
      </td>
      <td>
        {offEnd && (
          <span className="muted small" role="note">
            the end differs here, so the path cannot match it{' '}
          </span>
        )}
        <button className="small" aria-label={`Remove ${name} from the fixed`} onClick={() => fixing.remove(index)}>
          Remove
        </button>
      </td>
    </tr>
  )
}

/** "Constrain these": coordinates kept at one value along the whole path. */
function ConstrainSection({ plan, fixing, startAtoms }: { plan: ScanPathPlan; fixing: Fixing; startAtoms: Atoms }) {
  return (
    <section className="scan-path-section" aria-label="Constrain these">
      <p>
        <strong>Constrain these (optional)</strong>{' '}
        <span className="muted small">
          Kept fixed at one value at every point of every scan.{' '}
          A bond that forms or breaks, or a coordinate that is driven, cannot be kept fixed.
        </span>
      </p>
      {fixing.rows.length > 0 && (
        <table className="scan-path-held">
          <thead>
            <tr>
              <th>Coordinate (start's numbering)</th>
              <th>At “{plan.start.label}”</th>
              <th>At “{plan.end.label}”</th>
              <th>Keep at</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {fixing.rows.map((row, i) => (
              <FixedRow key={row.atoms.join('-')} fixing={fixing} row={row} index={i} startAtoms={startAtoms} />
            ))}
          </tbody>
        </table>
      )}
      <div className="scan-path-add">
        <AtomEntryFields
          entry={fixing.entry}
          label="Atoms to constrain"
          placeholder="atoms, e.g. 2 6 10 11"
          buttonLabel="Add a coordinate to constrain"
          onAdd={fixing.add}
        />
      </div>
    </section>
  )
}

/** The sentence under Points: how long the job takes at most and what it tries. */
function estimateText(settings: JobSettings, atomCount: number): string {
  const { tools, scanPath, chosen, pointCount, maxPoints, pointsBad } = settings
  if (pointsBad) return `Give 2 to ${maxPoints} points.`
  let time = ''
  if (chosen?.estimate && tools) {
    const seconds = secondsAtMost(chosen.estimate, pointCount)
    time = `: up to about ${duration(seconds)} for ${atomCount} atoms on ${tools.cores} core${tools.cores === 1 ? '' : 's'}`
  }
  const budgetMinutes = Math.round((scanPath?.budget_s ?? 3600) / 60)
  return `A relaxed scan of ${pointCount} points a stage, in the gas phase${time}. The recipe tries at most ${scanPath?.max_strategies ?? 4} strategies within ${budgetMinutes} minutes (downhill from a TS end first, then concerted, staged, reversed) and stops at the first path that passes the check. Local jobs shows how it goes.`
}

/** The number of points of each scan stage, and the estimate that follows from it. */
function PointsField({ settings, atomCount }: { settings: JobSettings; atomCount: number }) {
  return (
    <>
      <label className="field">
        <span>Points</span>
        <input aria-label="Points" value={settings.points} onChange={(event) => settings.setPoints(event.target.value)} />
      </label>
      <p className="muted small" aria-label="Scan path estimate">
        {estimateText(settings, atomCount)}
      </p>
    </>
  )
}

/** D114, D318b: a scan path between two nodes joined by an edge, run on this computer by a
 * fixed recipe with GFN2-xTB, g-xTB or MACE-OMOL-0 (A233). The dialog shows the atom match
 * (D113, reviewed when doubtful), the coordinates held at a TS end, the user's own coordinates
 * to drive (D119), the ones to keep fixed (D196), the method, the points and the time at most,
 * and starts the job. */
export function ScanPathDialog({
  startId,
  endId,
  onClose,
  onStarted,
  onSettings,
}: {
  startId: string
  endId: string
  onClose: () => void
  /** D297: a scan path started on this computer */
  onStarted?: (job: LocalJob) => void
  /** Settings › Local calculations, where g-xTB and MACE-OMOL-0 are installed */
  onSettings?: () => void
}) {
  const rows = useCoordinateRows()
  const scan = useScanPathPlan(startId, endId, rows)
  const { plan } = scan
  const endAtoms = useEndAtoms(plan)
  const atomCount = endAtoms.start.length
  const settings = useJobSettings(atomCount)
  const holding = useHeldCoordinates(plan, endAtoms, rows)
  const driving = useDrivenCoordinates(endAtoms, rows, holding.ticked)
  const fixing = useFixedCoordinates(plan, endAtoms, rows, holding.ticked)
  const job = useStartJob(onClose, onStarted)

  const driven = plan ? drivenOnThisComputer(plan, driving.rows, holding.ticked, endAtoms) : []
  const localRefusal = localRefusalReason(plan, driving.rows.length)

  const startJob = () => {
    if (!plan) return
    job.start({
      start_id: scan.ends.start,
      end_id: scan.ends.end,
      pairs: scan.pairs ?? [],
      start_member_id: scan.members.start,
      end_member_id: scan.members.end,
      held: holding.ticked.map((row) => ({ end: row.end, atoms: row.atoms })),
      drive: driving.rows.map((row) => ({ atoms: row.atoms, from: typedNumber(row.from), to: typedNumber(row.to) })),
      drive_order: driving.order,
      constrain: fixing.rows.map((row) => ({ atoms: row.atoms, value: typedNumber(row.value) })),
      points: settings.pointCount,
      method: settings.methodValue,
    })
  }

  return (
    <Modal
      title="Scan path"
      wide
      onClose={onClose}
      actions={
        <>
          <button onClick={scan.swapEnds} title="Run the path the other way">
            Swap ends
          </button>
          <button onClick={onClose}>Cancel</button>
          <StartButton
            notReady={!plan || scan.busy || !settings.scanPath || settings.pointsBad}
            sending={job.sending}
            blockers={{
              unavailable: settings.unavailable,
              localRefusal,
              unheldGuesses: holding.unheldGuesses,
              incompleteDriven: driving.incomplete,
              incompleteFixed: fixing.incomplete,
            }}
            onStart={startJob}
          />
        </>
      }
    >
      {scan.error && <p role="alert">{scan.error}</p>}
      {plan && (
        <div aria-label="Scan path plan" aria-busy={scan.busy}>
          <p>
            From “{plan.start.label}” to “{plan.end.label}”, charge {plan.charge}, multiplicity {plan.multiplicity}, on this computer. The
            path comes back as a path on the edge; its energies are for finding the top, not for comparing with DFT.
          </p>
          <MethodField settings={settings} onSettings={onSettings} />
          {localRefusal && (
            <div className="notice warn" role="status" aria-label="Local scan path refused">
              {localRefusal}
            </div>
          )}
          <MemberFields plan={plan} onPick={scan.pickMember} />
          <AtomMatchSection plan={plan} review={scan.review} onToggleReview={scan.toggleReview} onFix={scan.fixPairs} />
          {plan.species && (
            <SpeciesSection species={plan.species} plan={plan} clearance={scan.clearance} onClearance={scan.setClearance} />
          )}
          <HeldSections plan={plan} holding={holding} startAtoms={endAtoms.start} />
          <DriveSection driving={driving} heldTicked={holding.ticked} driven={driven} startAtoms={endAtoms.start} />
          <ConstrainSection plan={plan} fixing={fixing} startAtoms={endAtoms.start} />
          <PointsField settings={settings} atomCount={atomCount} />
          {job.error && <p role="alert">{job.error}</p>}
        </div>
      )}
      {!plan && !scan.error && <p className="muted">Matching the atoms…</p>}
    </Modal>
  )
}
