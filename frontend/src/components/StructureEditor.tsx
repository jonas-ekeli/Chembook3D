import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import {
  api,
  geometryToXyz,
  type BuilderDescription,
  type BuilderHold,
  type BuilderOptions,
  type BuilderParts,
  type BuilderStructure,
  type BuilderTool,
  type GeometryRows,
  type Node,
} from '../api'
import { parseXyz } from '../chem'
import { HydrogenDisplay } from '../display'
import { Modal } from './Modal'
import { Viewer3D, type AtomMarks } from './Viewer3D'
import { errorText } from '../util'
import { nodeName } from '../names'

// D142: Ketcher is large, so it is loaded only when Draw… is first opened.
const KetcherDrawer = lazy(() => import('./KetcherDrawer'))

const ADDED_BOND = '#2f9e44'
const REMOVED_BOND = '#e03131'
const FROZEN = '#1971c2'

function rowsOf(text: string | null): GeometryRows {
  return text ? parseXyz(text).map((atom) => [atom.element, atom.x, atom.y, atom.z]) : []
}

/** Atom numbers typed from 1, as picks from 0; null when they cannot be read. */
function typedPicks(text: string, count: number): number[] | null {
  const numbers = text
    .split(/[\s,;–-]+/)
    .filter(Boolean)
    .map((word) => Number(word))
  if (numbers.length > 4 || !numbers.every((number) => Number.isInteger(number) && number >= 1 && number <= count)) return null
  if (new Set(numbers).size !== numbers.length) return null
  return numbers.map((number) => number - 1)
}

const UNITS = { distance: 'Å', angle: '°', dihedral: '°' } as const

type Bond = [number, number]
type Kind = NonNullable<BuilderDescription['kind']>
type Side = BuilderDescription['sides'][number]
type Flip = NonNullable<BuilderDescription['flip']>
/** An atom (counted from 0) as it is shown: its element and its number from 1. */
type AtomName = (index: number) => string

function sameBond(first: Bond, second: Bond): boolean {
  return first[0] === second[0] && first[1] === second[1]
}

function frozenAtoms(structure: BuilderStructure): number[] {
  return structure.holds.filter((hold) => hold.atoms.length === 1).map((hold) => hold.atoms[0])
}

/** What the 3D view draws on the structure: frozen atoms, and bonds added or removed here. */
function structureMarks(structure: BuilderStructure): AtomMarks {
  return {
    labels: frozenAtoms(structure).map((index) => ({ index, text: 'frozen', colour: FROZEN })),
    lines: [
      ...structure.added.map(([from, to]) => ({ from, to, colour: ADDED_BOND })),
      ...structure.removed.map(([from, to]) => ({ from, to, colour: REMOVED_BOND })),
    ],
  }
}

function measuredText(value: number | null, kind: Kind | null): string {
  if (value === null) return ''
  return value.toFixed(kind === 'distance' ? 3 : 1)
}

/** What the Measure and set section works with: the measurement of the picked atoms, the value
 * in its field (typed, else measured) and the side that moves (chosen, else the default). */
function readMeasurement(described: BuilderDescription | null, typedValue: string | null, move: number | null) {
  const kind = described?.kind ?? null
  const value = typedValue ?? measuredText(described?.value ?? null, kind)
  return {
    kind,
    value,
    numeric: Number(value),
    sides: described?.sides ?? [],
    chosen: move ?? described?.default_side ?? null,
    bonded: described?.bonded,
    flip: kind === 'angle' ? (described?.flip ?? null) : null,
  }
}

/** What all the tools share: the last change said, the last error, and whether one is running. */
function useStatus() {
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  return { message, setMessage, error, setError, busy, setBusy }
}

/** The structure being edited, and the earlier and undone ones for Undo and Redo. */
function useStructureHistory(start: BuilderStructure) {
  const [structure, setStructure] = useState<BuilderStructure>(start)
  const [past, setPast] = useState<BuilderStructure[]>([])
  const [future, setFuture] = useState<BuilderStructure[]>([])

  /** Make `next` the structure, keeping the present one to go back to. */
  const record = (next: BuilderStructure) => {
    setPast([...past, structure])
    setFuture([])
    setStructure(next)
  }

  /** Go back one change; returns the structure gone back to, if there was one. */
  const stepBack = (): BuilderStructure | undefined => {
    const previous = past[past.length - 1]
    if (!previous) return
    setPast(past.slice(0, -1))
    setFuture([structure, ...future])
    setStructure(previous)
    return previous
  }

  /** Do the last undone change again; returns the structure it gives, if there was one. */
  const stepForward = (): BuilderStructure | undefined => {
    const next = future[0]
    if (!next) return
    setFuture(future.slice(1))
    setPast([...past, structure])
    setStructure(next)
    return next
  }

  return { structure, past, future, record, stepBack, stepForward }
}

/** The picked atoms, with everything that belongs to one pick and starts afresh with the next. */
function useSelection() {
  const [picks, setPicks] = useState<number[]>([])
  // The same as a ref, so that a tool still running can tell whether atoms were picked meanwhile.
  const latestPicks = useRef(picks)
  const [typed, setTyped] = useState('')
  // The new distance or angle as typed; null shows the measured one. Kept apart from it, so
  // that a measurement arriving late never replaces what was typed.
  const [typedValue, setTypedValue] = useState<string | null>(null)
  const [move, setMove] = useState<number | null>(null)
  // D166: bonds ticked to be left out when flipping (atom pairs from 0); cleared on a new pick.
  const [ignore, setIgnore] = useState<Bond[]>([])

  const pick = (next: number[]) => {
    if (next.join() !== picks.join()) setTypedValue(null)
    latestPicks.current = next
    setPicks(next)
    setMove(null)
    setIgnore([])
    setTyped(next.map((i) => i + 1).join(' '))
  }

  const toggle = (index: number) => {
    if (picks.includes(index)) pick(picks.filter((i) => i !== index))
    else pick(picks.length >= 4 ? [index] : [...picks, index])
  }

  return { picks, latestPicks, pick, toggle, typed, setTyped, typedValue, setTypedValue, move, setMove, ignore, setIgnore }
}

/** The names of the built-in fragments and molecules, fetched once. */
function useBuilderParts(setError: (error: string) => void) {
  const [parts, setParts] = useState<BuilderParts | null>(null)

  useEffect(() => {
    api.builderParts().then(setParts, (err: unknown) => setError(errorText(err)))
  }, [setError])

  return parts
}

/** The backend's description of the structure and the picked atoms, asked again whenever either
 * changes. `isCurrent` is false while `described` still belongs to an earlier structure or pick. */
function useDescription(
  structure: BuilderStructure,
  picks: number[],
  node: Node,
  ignore: Bond[],
) {
  const [described, setDescribed] = useState<BuilderDescription | null>(null)
  // Why the last measurement failed; kept apart from the tools' error, so the next one clears it.
  const [error, setError] = useState<string | null>(null)
  // What `described` was measured on.
  const [measured, setMeasured] = useState<{ structure: BuilderStructure; picks: number[]; ignore: Bond[] } | null>(null)

  useEffect(() => {
    let current = true
    api.builderDescribe(structure, picks, node.charge, node.multiplicity, ignore).then(
      (answer) => {
        if (!current) return
        setDescribed(answer)
        setError(null)
        setMeasured({ structure, picks, ignore })
      },
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [structure, picks, node.charge, node.multiplicity, ignore])

  const isCurrent = measured?.structure === structure && measured.picks === picks && measured.ignore === ignore
  return { described, isCurrent, error }
}

/** The tools that may take atoms away, after which a number can mean another atom. */
const RENUMBERING_TOOLS: BuilderTool[] = ['delete', 'redraw']

/** What changes the structure: the backend's tools, Undo and Redo. */
function useStructureTools(
  history: ReturnType<typeof useStructureHistory>,
  selection: ReturnType<typeof useSelection>,
  status: ReturnType<typeof useStatus>,
) {
  const { structure } = history
  const { picks, latestPicks, pick, typedValue, setTypedValue } = selection
  const { setMessage, setError, setBusy } = status

  /** Run a tool on the atoms `on`; returns whether it worked. */
  const run = async (tool: BuilderTool, options: BuilderOptions = {}, on: number[] = picks): Promise<boolean> => {
    const picksBefore = latestPicks.current
    setBusy(true)
    setError(null)
    try {
      const result = await api.builderEdit(structure, on, tool, options)
      const { rows, added, removed, changed, holds, minimized_from, minimized_metals } = result
      history.record({ rows, added, removed, changed, holds, minimized_from, minimized_metals })
      // Atoms picked while the tool ran stay picked, unless it numbered the atoms anew.
      const keepsPicks = latestPicks.current !== picksBefore && !RENUMBERING_TOOLS.includes(tool)
      // Minimize and the list of holds leave the picked atoms as they were.
      if (tool !== 'minimize' && on === picks && !keepsPicks) pick(result.picks)
      // Back to the measured value, unless another was typed while the tool ran.
      setTypedValue((now) => (now === typedValue ? null : now))
      setMessage(result.message)
      return true
    } catch (err) {
      setError(errorText(err))
      return false
    } finally {
      setBusy(false)
    }
  }

  /** After Undo or Redo: keep only picks of atoms that still exist, and say what happened. */
  const showStep = (shown: BuilderStructure, what: string) => {
    pick(picks.filter((i) => i < shown.rows.length))
    setTypedValue(null)
    setMessage(what)
    setError(null)
  }

  const undo = () => {
    const previous = history.stepBack()
    if (previous) showStep(previous, 'Undone')
  }

  const redo = () => {
    const next = history.stepForward()
    if (next) showStep(next, 'Redone')
  }

  return { run, undo, redo }
}

type RunTool = ReturnType<typeof useStructureTools>['run']

/** Saving the structure: into this node, a derived one or (`newNode`) always a new one. */
function useSave(
  nodeId: string,
  xyz: string,
  status: ReturnType<typeof useStatus>,
  onSaved: (node: Node, derived: boolean) => void,
) {
  return async (newNode: boolean) => {
    status.setBusy(true)
    status.setError(null)
    try {
      const result = await api.setGeometry(nodeId, xyz, newNode)
      onSaved(result.node, result.derived)
    } catch (err) {
      status.setError(errorText(err))
      status.setBusy(false)
    }
  }
}

/** The 2D drawer: D142 Draw… (a new molecule, the drawing kept as `drawn` for next time) and
 * D143 Draw from this structure (`drawing` then holds the structure's molfile). */
function useSketcher(structure: BuilderStructure, status: ReturnType<typeof useStatus>) {
  const [drawing, setDrawing] = useState<null | 'new' | { molfile: string }>(null)
  const [drawn, setDrawn] = useState<string | null>(null)

  const drawFromStructure = async () => {
    status.setBusy(true)
    status.setError(null)
    try {
      setDrawing(await api.builderDrawing(structure))
    } catch (err) {
      status.setError(errorText(err))
    } finally {
      status.setBusy(false)
    }
  }

  const drawNew = () => {
    status.setError(null)
    setDrawing('new')
  }

  const closeDrawer = () => setDrawing(null)

  return { drawing, drawn, setDrawn, drawFromStructure, drawNew, closeDrawer }
}

/** The dialog's buttons: close, and save in the ways the node allows. */
function SaveActions({
  hasCalculations,
  cannotSave,
  onClose,
  onSave,
}: {
  hasCalculations: boolean
  cannotSave: boolean
  onClose: () => void
  onSave: (newNode: boolean) => Promise<void>
}) {
  return (
    <>
      <button onClick={onClose}>Close</button>
      {!hasCalculations && (
        <button disabled={cannotSave} onClick={() => void onSave(true)} title="Keep this node as it is and save the structure as a new node derived from it">
          Save as a new node
        </button>
      )}
      <button className="primary" disabled={cannotSave} onClick={() => void onSave(hasCalculations)}>
        {hasCalculations ? 'Save as derived node' : 'Save'}
      </button>
    </>
  )
}

/** The left side: the structure in 3D, where atoms are picked, with its formula below. */
function StructureView({
  node,
  xyz,
  structure,
  selection,
  described,
}: {
  node: Node
  xyz: string
  structure: BuilderStructure
  selection: ReturnType<typeof useSelection>
  described: BuilderDescription | null
}) {
  return (
    <div className="structure-editor-view">
      <HydrogenDisplay.Provider value="all">
        <Viewer3D
          models={xyz ? [{ xyz }] : []}
          rotation={node.view_rotation}
          picking={{ atoms: selection.picks, onToggle: selection.toggle }}
          marks={structureMarks(structure)}
          keepView
        />
      </HydrogenDisplay.Provider>
      <p className="muted small" aria-label="Structure summary">
        {described ? `${described.formula || 'No atoms'} · ${described.atom_count} atoms` : ' '}
        {node.calculation_count > 0 && ' · this node has calculations, so saving makes a derived node'}
      </p>
    </div>
  )
}

/** Undo, Redo and Draw from this structure. */
function HistoryRow({
  history,
  tools,
  busy,
  onDraw,
}: {
  history: ReturnType<typeof useStructureHistory>
  tools: ReturnType<typeof useStructureTools>
  busy: boolean
  onDraw: () => Promise<void>
}) {
  return (
    <div className="row">
      <button className="small" disabled={!history.past.length || busy} onClick={tools.undo}>
        Undo
      </button>
      <button className="small" disabled={!history.future.length || busy} onClick={tools.redo}>
        Redo
      </button>
      <button
        className="small"
        disabled={!history.structure.rows.length || busy}
        onClick={() => void onDraw()}
        title="Change the structure in 2D; atoms you leave as they are stay where they are in 3D"
      >
        Draw from this structure…
      </button>
    </div>
  )
}

/** The field that shows the picked atoms' numbers and takes typed ones. */
function PickedAtomsField({
  selection,
  count,
  busy,
  onError,
}: {
  selection: ReturnType<typeof useSelection>
  /** How many atoms the structure has. */
  count: number
  busy: boolean
  onError: (error: string) => void
}) {
  const { picks, pick, typed, setTyped } = selection
  const pickTyped = () => {
    const next = typedPicks(typed, count)
    if (next) pick(next)
    else onError(`Give up to 4 different atom numbers between 1 and ${count}`)
  }
  return (
    <label className="field">
      <span>Picked atoms</span>
      <span className="row">
        <input
          aria-label="Picked atoms"
          placeholder="click atoms, or type e.g. 1 2 3"
          value={typed}
          // A tool that is running sets this field when it answers, so nothing typed
          // meanwhile is lost to it.
          disabled={busy}
          onChange={(event) => setTyped(event.target.value)}
          onKeyDown={(event) => event.key === 'Enter' && pickTyped()}
        />
        <button className="small" onClick={pickTyped}>
          Pick
        </button>
        {picks.length > 0 && (
          <button className="small" onClick={() => pick([])}>
            Clear
          </button>
        )}
      </span>
    </label>
  )
}

/** The picked atoms by name, with the distance or angle between them. */
function PickedLine({ picks, described, atomName }: { picks: number[]; described: BuilderDescription | null; atomName: AtomName }) {
  if (!picks.length) return null
  const kind = described?.kind ?? null
  const value = described?.value ?? null
  return (
    <p className="mono small" aria-label="Picked">
      {picks.map(atomName).join('–')}
      {kind && value !== null && (
        <>
          : {measuredText(value, kind)} {UNITS[kind]}
        </>
      )}
    </p>
  )
}

/** Two to four picked atoms: set or hold their distance or angle, flip, turn and bond. */
function MeasureSection({
  measurement,
  selection,
  waiting,
  atomName,
  run,
}: {
  measurement: ReturnType<typeof readMeasurement>
  selection: ReturnType<typeof useSelection>
  /** The buttons that use the measurement wait for the one of the present structure and pick. */
  waiting: boolean
  atomName: AtomName
  run: RunTool
}) {
  // Kept here, not in the row that shows it: this component stays mounted while it shows
  // nothing, so the angle typed is still there for the next pair of atoms.
  const [turn, setTurn] = useState('120')
  const { kind, value, numeric, sides, chosen, bonded, flip } = measurement
  if (!kind) return null
  const unusable = waiting || value.trim() === '' || !Number.isFinite(numeric)
  return (
    <section className="structure-editor-section" aria-label="Measure and set">
      <label className="field">
        <span>Set the {kind} to</span>
        <span className="row">
          <input aria-label={`New ${kind}`} className="number" value={value} onChange={(event) => selection.setTypedValue(event.target.value)} />
          <span>{UNITS[kind]}</span>
          <button className="small primary" disabled={unusable} onClick={() => void run(kind, { value: numeric, move: chosen })}>
            Set
          </button>
          <button
            className="small"
            disabled={unusable}
            title={`Keep this ${kind} at the value typed when minimizing`}
            onClick={() => void run('hold', { value: numeric })}
          >
            Hold
          </button>
        </span>
      </label>
      {sides.length === 2 && <MovingSide sides={sides} chosen={chosen} atomName={atomName} onChoose={selection.setMove} />}
      {flip && <FlipRow flip={flip} selection={selection} waiting={waiting} atomName={atomName} run={run} />}
      {kind === 'distance' && (
        <div className="row">
          {sides[0]?.whole && bonded && (
            <>
              <span className="small">Turn about the bond by</span>
              <input aria-label="Turn by" className="number" value={turn} onChange={(event) => setTurn(event.target.value)} />
              <span className="small">°</span>
              <button
                className="small"
                disabled={waiting || !Number.isFinite(Number(turn))}
                onClick={() => void run('rotate', { value: Number(turn), move: chosen })}
              >
                Turn
              </button>
            </>
          )}
          <button className="small" disabled={waiting} onClick={() => void run('bond', { present: !bonded })}>
            {bonded ? 'Remove bond' : 'Add bond'}
          </button>
        </div>
      )}
    </section>
  )
}

function sideLabel(side: Side, atomName: AtomName): string {
  if (!side.whole) return `${atomName(side.atom)} and the atoms bonded only to it (${side.count})`
  const plural = side.count === 1 ? '' : 's'
  return `${atomName(side.atom)}'s side (${side.count} atom${plural})`
}

/** The choice of which end's atoms move when the value is set. */
function MovingSide({
  sides,
  chosen,
  atomName,
  onChoose,
}: {
  sides: Side[]
  chosen: number | null
  atomName: AtomName
  onChoose: (atom: number) => void
}) {
  return (
    <fieldset className="sides" aria-label="Which side moves">
      <legend className="small">Moves</legend>
      {sides.map((side) => (
        <label key={side.atom} className="small">
          <input type="radio" name="side" checked={chosen === side.atom} onChange={() => onChoose(side.atom)} />
          {sideLabel(side, atomName)}
        </label>
      ))}
      {!sides[0].whole && <p className="muted small">The two sides are joined (a ring or a chelate), so only the end atom moves.</p>}
    </fieldset>
  )
}

/** What the Flip button's tooltip says: why it cannot flip, what to do first, or what it does. */
function flipHint(flip: Flip, picks: number[], atomName: AtomName): string {
  if (flip.error !== null) return flip.error
  if (flip.tie.length) return 'Tied to the rest past the third atom: tick a bond to ignore'
  return `Swap ${atomName(picks[0])} and ${atomName(picks[1])} by a 180° turn about the line from their middle towards ${atomName(picks[2])} (${flip.count} atoms turn)`
}

/** D166, three atoms picked: swap the first two, ignoring ticked bonds where a ring ties them. */
function FlipRow({
  flip,
  selection,
  waiting,
  atomName,
  run,
}: {
  flip: Flip
  selection: ReturnType<typeof useSelection>
  waiting: boolean
  atomName: AtomName
  run: RunTool
}) {
  const { picks, ignore, setIgnore } = selection
  const isIgnored = (bond: Bond) => ignore.some((ignored) => sameBond(ignored, bond))
  // The tie's bonds and those already ticked, which stay listed to be unticked.
  const tieBonds = [...ignore, ...flip.tie.filter((bond) => !isIgnored(bond))]
  const setIgnored = (bond: Bond, ticked: boolean) =>
    setIgnore(ticked ? [...ignore, bond] : ignore.filter((ignored) => !sameBond(ignored, bond)))
  return (
    <div className="row" aria-label="Flip">
      <button
        className="small"
        disabled={waiting || flip.error !== null || flip.tie.length > 0}
        title={flipHint(flip, picks, atomName)}
        onClick={() => void run('flip', { ignore })}
      >
        Flip {atomName(picks[0])} ↔ {atomName(picks[1])}
      </button>
      {tieBonds.length > 0 && (
        <span className="flip-tie small" aria-label="Bonds to ignore">
          Tied; ignore
          {tieBonds.map((bond) => (
            <label key={bond.join('-')}>
              <input type="checkbox" checked={isIgnored(bond)} onChange={(event) => setIgnored(bond, event.target.checked)} />
              {atomName(bond[0])}–{atomName(bond[1])}
            </label>
          ))}
        </span>
      )}
    </div>
  )
}

/** One picked atom: add an atom to it, or replace it with a fragment. */
function AtomSection({ picks, parts, busy, run }: { picks: number[]; parts: BuilderParts | null; busy: boolean; run: RunTool }) {
  // This component stays mounted while it shows nothing, so these are kept between picks.
  const [added, setAdded] = useState('H')
  const [fragment, setFragment] = useState('Me')
  const [fragmentSmiles, setFragmentSmiles] = useState('')
  if (picks.length !== 1) return null
  const ownSmiles = fragment === '*'
  const replace = () => {
    if (ownSmiles) void run('fragment', { smiles: fragmentSmiles })
    else void run('fragment', { name: fragment })
  }
  return (
    <section className="structure-editor-section" aria-label="Atom">
      <div className="row">
        <span className="small">Add</span>
        <input aria-label="Element to add" className="element" value={added} onChange={(event) => setAdded(event.target.value)} />
        <button className="small" disabled={busy || !added.trim()} onClick={() => void run('add_atom', { element: added })}>
          Add atom
        </button>
      </div>
      <div className="row">
        <span className="small">Replace with</span>
        <select aria-label="Fragment" value={fragment} onChange={(event) => setFragment(event.target.value)}>
          {(parts?.fragments ?? []).map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
          <option value="*">SMILES…</option>
        </select>
        {ownSmiles && (
          <input
            aria-label="Fragment SMILES"
            className="mono"
            placeholder="*c1ccccc1"
            title="A SMILES with one * where it attaches"
            value={fragmentSmiles}
            onChange={(event) => setFragmentSmiles(event.target.value)}
          />
        )}
        <button className="small" disabled={busy || (ownSmiles && !fragmentSmiles.trim())} onClick={replace}>
          Replace
        </button>
      </div>
    </section>
  )
}

/** Any picked atoms: change their element, delete them, or add hydrogens to them. */
function ChangeSection({ picks, busy, run }: { picks: number[]; busy: boolean; run: RunTool }) {
  // This component stays mounted while it shows nothing, so these are kept between picks.
  const [element, setElement] = useState('C')
  const [bonds, setBonds] = useState('')
  if (!picks.length) return null
  return (
    <section className="structure-editor-section" aria-label="Change or delete">
      <div className="row">
        <span className="small">Element</span>
        <input aria-label="New element" className="element" value={element} onChange={(event) => setElement(event.target.value)} />
        <button className="small" disabled={busy || !element.trim()} onClick={() => void run('element', { element })}>
          Change
        </button>
      </div>
      <div className="row">
        <button className="small" disabled={busy} onClick={() => void run('delete')}>
          Delete
        </button>
        <button className="small" disabled={busy} onClick={() => void run('delete', { with_hydrogens: true })}>
          Delete with its hydrogens
        </button>
      </div>
      <div className="row">
        <span className="small">Add H until</span>
        <input
          aria-label="Bonds wanted"
          className="element"
          placeholder="usual"
          title="Leave empty for the element's usual number (C 4, N 3, O 2)"
          value={bonds}
          onChange={(event) => setBonds(event.target.value)}
        />
        <span className="small">bonds</span>
        <button
          className="small"
          disabled={busy || (bonds.trim() !== '' && !Number.isInteger(Number(bonds)))}
          onClick={() => void run('hydrogens', bonds.trim() ? { bonds: Number(bonds) } : {})}
        >
          Add hydrogens
        </button>
      </div>
    </section>
  )
}

/** D141, at most one atom picked: add a molecule (built in, from a node, from SMILES or
 * drawn), or with nothing picked a lone atom. */
function AddMoleculeSection({
  picks,
  parts,
  nodes,
  busy,
  atomName,
  run,
  onDraw,
}: {
  picks: number[]
  parts: BuilderParts | null
  nodes: Node[]
  busy: boolean
  atomName: AtomName
  run: RunTool
  onDraw: () => void
}) {
  // This component stays mounted while it shows nothing, so these are kept between picks.
  const [molecule, setMolecule] = useState('')
  const [smiles, setSmiles] = useState('')
  const [lone, setLone] = useState('C')
  if (picks.length > 1) return null
  const nodesWithStructure = nodes.filter((other) => other.xyz)

  const addMolecule = () => {
    if (molecule.startsWith('node:')) {
      const other = nodes.find((candidate) => candidate.id === molecule.slice(5))
      if (other) void run('molecule', { atoms: rowsOf(other.xyz), what: `“${nodeName(other)}”` })
    } else if (molecule) {
      void run('molecule', { name: molecule })
    }
  }

  return (
    <section className="structure-editor-section" aria-label="Add a molecule">
      <div className="row">
        <span className="small">{picks.length ? `Beside ${atomName(picks[0])}` : 'Add'}</span>
        <select aria-label="Molecule" value={molecule} onChange={(event) => setMolecule(event.target.value)}>
          <option value="">a molecule…</option>
          <optgroup label="Built in">
            {(parts?.molecules ?? []).map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </optgroup>
          {nodesWithStructure.length > 0 && (
            <optgroup label="Nodes">
              {nodesWithStructure.map((other) => (
                <option key={other.id} value={`node:${other.id}`}>
                  {nodeName(other)}
                </option>
              ))}
            </optgroup>
          )}
        </select>
        <button className="small" disabled={busy || !molecule} onClick={addMolecule}>
          Add
        </button>
      </div>
      <div className="row">
        <span className="small">From SMILES</span>
        <input aria-label="SMILES" className="mono" placeholder="CC(=O)O" value={smiles} onChange={(event) => setSmiles(event.target.value)} />
        <button className="small" disabled={busy || !smiles.trim()} onClick={() => void run('smiles', { smiles })}>
          Add SMILES
        </button>
      </div>
      <div className="row">
        <span className="small">Drawn in 2D</span>
        <button className="small" disabled={busy} onClick={onDraw} title="Draw a molecule, or a fragment with an attachment point, and convert it to 3D">
          Draw…
        </button>
      </div>
      {picks.length === 0 && (
        <div className="row">
          <span className="small">A lone atom</span>
          <input aria-label="Lone atom" className="element" value={lone} onChange={(event) => setLone(event.target.value)} />
          <button className="small" disabled={busy || !lone.trim()} onClick={() => void run('add_atom', { element: lone })}>
            Add atom
          </button>
        </div>
      )}
    </section>
  )
}

function changedAtomsLabel(changed: number): string {
  if (!changed) return 'What changed (nothing yet)'
  const plural = changed === 1 ? '' : 's'
  return `The ${changed} changed atom${plural} and two bonds round them`
}

/** D140: freeze atoms, the list of what is held, and Minimize with its choices. */
function MinimizeSection({
  structure,
  picks,
  busy,
  atomName,
  run,
}: {
  structure: BuilderStructure
  picks: number[]
  busy: boolean
  atomName: AtomName
  run: RunTool
}) {
  const [everything, setEverything] = useState(false)
  const [relaxMetals, setRelaxMetals] = useState(false)
  const frozen = frozenAtoms(structure)
  const changed = structure.changed.length
  // With nothing changed yet there is only everything to minimize.
  const minimizeAll = everything || !changed
  return (
    <section className="structure-editor-section" aria-label="Minimize">
      {picks.length > 0 && (
        <div className="row">
          <button className="small" disabled={busy} onClick={() => void run('freeze')} title="Keep the picked atoms where they are when minimizing">
            Freeze
          </button>
          {picks.some((i) => frozen.includes(i)) && (
            <button className="small" disabled={busy} onClick={() => void run('unfreeze')}>
              Unfreeze
            </button>
          )}
        </div>
      )}
      {structure.holds.length > 0 && (
        <ul className="small holds" aria-label="Held">
          {structure.holds.map((hold, index) => (
            <HoldRow
              key={`${hold.atoms.join('-')}:${hold.value ?? ''}`}
              hold={hold}
              names={hold.atoms.map(atomName)}
              busy={busy}
              onValue={(value) => void run('hold', { value }, hold.atoms)}
              onRelease={() => void run('release', { index })}
            />
          ))}
        </ul>
      )}
      <fieldset className="sides" aria-label="What Minimize moves">
        <label className="small">
          <input type="radio" name="minimize" checked={!minimizeAll} disabled={!changed} onChange={() => setEverything(false)} />
          {changedAtomsLabel(changed)}
        </label>
        <label className="small">
          <input type="radio" name="minimize" checked={minimizeAll} onChange={() => setEverything(true)} />
          Everything
        </label>
      </fieldset>
      <fieldset className="sides" aria-label="Metals">
        <label className="small" title="Each metal keeps its bond lengths and angles (D140)">
          <input type="radio" name="metals" checked={!relaxMetals} onChange={() => setRelaxMetals(false)} />
          Metals keep their shape
        </label>
        <label className="small" title="Metal bonds go to UFF's lengths and the angles to the nearest ideal shape (D146)">
          <input type="radio" name="metals" checked={relaxMetals} onChange={() => setRelaxMetals(true)} />
          Metals relax
        </label>
      </fieldset>
      <div className="row">
        <button
          className="small"
          disabled={busy || structure.rows.length < 2}
          onClick={() => void run('minimize', { everything: minimizeAll, metals: relaxMetals ? 'relax' : 'keep' })}
        >
          Minimize
        </button>
        <span className="muted small">A quick UFF clean-up; frozen and held stay.</span>
      </div>
    </section>
  )
}

const HOLD_NAMES = { 2: 'Distance', 3: 'Angle', 4: 'Dihedral' } as Record<number, string>

/** D140: one entry of the list of holds; a held value can be changed in place. */
function HoldRow({
  hold,
  names,
  busy,
  onValue,
  onRelease,
}: {
  hold: BuilderHold
  names: string[]
  busy: boolean
  onValue: (value: number) => void
  onRelease: () => void
}) {
  const distance = hold.atoms.length === 2
  const shown = hold.value === null ? '' : hold.value.toFixed(distance ? 3 : 1)
  const [text, setText] = useState(shown)
  const commit = () => {
    const typed = Number(text)
    if (text.trim() !== '' && Number.isFinite(typed) && text !== shown) onValue(typed)
  }
  return (
    <li className="row">
      {hold.atoms.length === 1 ? (
        <span style={{ color: FROZEN }}>{names[0]} frozen</span>
      ) : (
        <>
          <span>
            {HOLD_NAMES[hold.atoms.length]} {names.join('–')} at
          </span>
          <input
            aria-label={`Held ${HOLD_NAMES[hold.atoms.length].toLowerCase()} ${names.join('–')}`}
            className="number"
            value={text}
            disabled={busy}
            onChange={(event) => setText(event.target.value)}
            onBlur={commit}
            onKeyDown={(event) => event.key === 'Enter' && commit()}
          />
          <span>{distance ? 'Å' : '°'}</span>
        </>
      )}
      <button className="small" disabled={busy} onClick={onRelease} aria-label={`Stop holding ${names.join('–')}`} title="Stop holding">
        ×
      </button>
    </li>
  )
}

/** The bonds added or removed here, listed in the colours they have in the 3D view. */
function BondChanges({ structure, atomName }: { structure: BuilderStructure; atomName: AtomName }) {
  if (!structure.added.length && !structure.removed.length) return null
  return (
    <section className="structure-editor-section" aria-label="Bonds changed">
      <p className="small">
        Bonds changed here decide which atoms move together; they are not saved with the coordinates.
      </p>
      <ul className="small">
        {structure.added.map(([a, b]) => (
          <li key={`a${a}-${b}`} style={{ color: ADDED_BOND }}>
            Added {atomName(a)}–{atomName(b)}
          </li>
        ))}
        {structure.removed.map(([a, b]) => (
          <li key={`r${a}-${b}`} style={{ color: REMOVED_BOND }}>
            Removed {atomName(a)}–{atomName(b)}
          </li>
        ))}
      </ul>
    </section>
  )
}

/** The last change, any error, and a warning about the electron count. */
function Notices({ message, error, electronsNote }: { message: string | null; error: string | null; electronsNote?: string | null }) {
  return (
    <>
      {message && (
        <p className="small" role="status" aria-label="Last change">
          {message}
        </p>
      )}
      {error && (
        <p className="small warning" role="alert">
          {error}
        </p>
      )}
      {electronsNote && (
        <p className="small warning" aria-label="Electrons">
          {electronsNote}
        </p>
      )}
    </>
  )
}

/** What the drawer says Convert to 3D will do with the drawing. */
function drawerHelp(fromStructure: boolean, picks: number[], atomName: AtomName): string {
  if (fromStructure) {
    return 'Change the structure in 2D. Convert to 3D puts it back: atoms left as they were stay where they are in 3D, and Minimize cleans up round the changes.'
  }
  if (picks.length === 1) {
    return `Convert to 3D adds the drawing beside ${atomName(picks[0])}; a drawing with an attachment point (or an R# atom) replaces ${atomName(picks[0])}.`
  }
  return 'Convert to 3D adds the drawing to the structure. To replace an atom with a drawn fragment, pick it first and draw an attachment point.'
}

/** The 2D drawer's window, while it is open. */
function SketcherWindow({
  sketcher,
  picks,
  atomName,
  status,
  run,
}: {
  sketcher: ReturnType<typeof useSketcher>
  picks: number[]
  atomName: AtomName
  status: ReturnType<typeof useStatus>
  run: RunTool
}) {
  const { drawing, drawn, setDrawn, closeDrawer } = sketcher
  if (!drawing) return null
  return (
    <Suspense
      fallback={
        <div className="ketcher-drawer" role="status">
          Loading the drawer…
        </div>
      }
    >
      <KetcherDrawer
        start={drawing === 'new' ? drawn : drawing.molfile}
        help={drawerHelp(drawing !== 'new', picks, atomName)}
        busy={status.busy}
        error={status.error}
        onConvert={(result) => {
          if (drawing === 'new') setDrawn(result.ket)
          void run(drawing === 'new' ? 'drawing' : 'redraw', { molfile: result.molfile }).then(
            (done) => done && closeDrawer(),
          )
        }}
        onClose={(ket) => {
          if (drawing === 'new' && ket !== null) setDrawn(ket)
          closeDrawer()
        }}
      />
    </Suspense>
  )
}

/** Asked before closing a window with changes that were not saved. */
function DiscardDialog({ onKeep, onDiscard }: { onKeep: () => void; onDiscard: () => void }) {
  return (
    <Modal
      title="Close without saving?"
      onClose={onKeep}
      actions={
        <>
          <button onClick={onKeep}>Keep editing</button>
          <button className="primary" onClick={onDiscard}>
            Discard changes
          </button>
        </>
      }
    >
      <p>The changes made in this window are not saved.</p>
    </Modal>
  )
}

/** D139: change a node's structure in 3D and save it through the node's own rules (in place
 * without calculations, else a derived node; or always a new node). Atoms are picked by
 * clicking them or typing their numbers; the tools offered follow how many are picked. Every
 * change can be undone until the window is closed; nothing is stored before saving. D140: atoms
 * frozen and distances, angles and dihedrals held for Minimize, a quick UFF clean-up of what
 * changed (or everything). D141: a lone atom to start from, hydrogens up to a number of bonds,
 * and molecules and fragments from SMILES. */
export function StructureEditor({
  node,
  nodes,
  onClose,
  onSaved,
}: {
  node: Node
  /** Nodes whose structures can be put beside this one. */
  nodes: Node[]
  onClose: () => void
  onSaved: (node: Node, derived: boolean) => void
}) {
  const start: BuilderStructure = useMemo(
    () => ({ rows: rowsOf(node.xyz), added: [], removed: [], changed: [], holds: [] }),
    [node.xyz],
  )
  const history = useStructureHistory(start)
  const selection = useSelection()
  const status = useStatus()
  const [closing, setClosing] = useState(false)
  const { structure } = history
  const { picks } = selection

  const parts = useBuilderParts(status.setError)
  const { described, isCurrent, error: measuringError } = useDescription(structure, picks, node, selection.ignore)
  const tools = useStructureTools(history, selection, status)
  const sketcher = useSketcher(structure, status)

  const changed = history.past.length > 0
  const count = structure.rows.length
  const xyz = count ? geometryToXyz(structure.rows) : ''
  const hasCalculations = node.calculation_count > 0
  const save = useSave(node.id, xyz, status, onSaved)
  const close = () => (changed ? setClosing(true) : onClose())
  const atomName: AtomName = (index) => `${structure.rows[index]?.[0] ?? '?'}${index + 1}`
  const measurement = readMeasurement(described, selection.typedValue, selection.move)
  const { busy } = status
  const { run } = tools

  return (
    <Modal
      title={`Edit structure: “${nodeName(node)}”`}
      // The drawer lies over this window and closes itself.
      onClose={sketcher.drawing ? () => undefined : close}
      wide
      actions={<SaveActions hasCalculations={hasCalculations} cannotSave={!changed || !count || busy} onClose={close} onSave={save} />}
    >
      <div className="structure-editor">
        <StructureView node={node} xyz={xyz} structure={structure} selection={selection} described={described} />
        <div className="structure-editor-tools">
          <HistoryRow history={history} tools={tools} busy={busy} onDraw={sketcher.drawFromStructure} />
          <PickedAtomsField selection={selection} count={count} busy={busy} onError={status.setError} />
          <PickedLine picks={picks} described={described} atomName={atomName} />
          <MeasureSection measurement={measurement} selection={selection} waiting={busy || !isCurrent} atomName={atomName} run={run} />
          <AtomSection picks={picks} parts={parts} busy={busy} run={run} />
          <ChangeSection picks={picks} busy={busy} run={run} />
          <AddMoleculeSection picks={picks} parts={parts} nodes={nodes} busy={busy} atomName={atomName} run={run} onDraw={sketcher.drawNew} />
          <MinimizeSection structure={structure} picks={picks} busy={busy} atomName={atomName} run={run} />
          <BondChanges structure={structure} atomName={atomName} />
          <Notices message={status.message} error={status.error ?? measuringError} electronsNote={described?.electrons_note} />
        </div>
      </div>
      <SketcherWindow sketcher={sketcher} picks={picks} atomName={atomName} status={status} run={run} />
      {closing && <DiscardDialog onKeep={() => setClosing(false)} onDiscard={onClose} />}
    </Modal>
  )
}
