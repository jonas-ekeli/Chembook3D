import { useEffect, useRef, useState, type DragEvent } from 'react'
import {
  api,
  geometryToXyz,
  speciesChip,
  ROLES,
  STATUS_LABEL,
  STATUSES,
  type Calculation,
  type Canvas,
  type GeometryRows,
  HISTORY_PAGE,
  type HistoryEntry,
  type IrcSummary,
  type LocalJob,
  type Node,
  type NodeDeletePreview,
  type NodeFields,
  type RemoteServer,
  type Settings,
} from '../api'
import { CalculationList } from './CalculationList'
import { Notes, TextField } from './Fields'
import { useField, useSent, type Saved } from '../drafts'
import { PopOut, PopOutButton } from './PopOut'
import { usePopOut } from '../popOut'
import { HistoryList } from './HistoryList'
import { UndoImportDialog } from './UndoImportDialog'
import { UndoNodeMergeDialog } from './MergeNodesDialog'
import { ConfirmDialog } from './ConfirmDialog'
import { PinnedNotesSection } from './NoteContent'
import { NodeHandover } from './NodeHandover'
import { ReportedSection } from './ReportedEnergies'
import { SplitDialog } from './PathwayInspectors'
import { StericsSection } from './Sterics'
import { recordNames } from '../names'
import { Vibrations } from './Vibrations'
import { SpeciesConcentration } from './SpeciesConcentration'
import { StepMovie, type Movie } from './StepMovie'
import { Viewer3D } from './Viewer3D'
import { XyzEditor } from './XyzEditor'
import { PathEdgeSection } from './ScanPathsOnEdge'
import { MoreMenu, type MenuItem } from './MoreMenu'
import { Icon } from '../icons'
import { cardEnergy, levelWarnings, minus, type CanvasEnergy } from '../cardEnergy'
import { errorText, hartree, stepOf } from '../util'
import { useRequest, type Request } from '../commands'

const SYSTEM_TAGS = new Set(['optimization-incomplete'])

/** D154, D158: the backend's warnings that a frequency job's imaginary count is wrong for the role. */
const IMAGINARY_WARNINGS = new Set(['W-IMAG-TS', 'W-IMAG-MIN'])

/** D179: the sections the header's jump bar scrolls to, in the panel's order. */
type JumpKey = 'details' | 'structure' | 'calculations' | 'transitions' | 'notes' | 'history'

type NodeInspectorProps = {
  node: Node
  canvas: Canvas
  refreshKey: number
  onChanged: (node: Node, notice?: string) => void
  onSelect: (id: string) => void
  onSelectGroup: (id: string) => void
  onSelectBranch: (id: string) => void
  onSelectTransition: (id: string) => void
  onDeleted: () => void
  onImport: () => void
  onDropFiles: (files: File[]) => void
  onRefresh: () => void
  isReference: boolean
  onUseAsReference: () => void
  /** D85: write a pinned note; null for a new one. */
  onEditNote: (noteId: string | null) => void
  /** The display unit for the step movie's energies (D101). */
  settings: Settings | null
  /** Servers logged in to, for "Send to <server>" (D122f). */
  servers?: RemoteServer[]
  /** D131: open the node's IRC window. */
  onIrc?: () => void
  /** D262: merge another free species into this one */
  onMerge?: () => void
  /** D213: Refine geometry… on this computer */
  onRefine?: () => void
  /** D261: a "Fix imaginary mode" job started from one of the node's frequency jobs */
  onFixMode?: (job: LocalJob) => void
  /** D240: a single point of the structure on this computer */
  onSinglePoint?: () => void
  /** D318: the CREST conformer search dialog */
  onConformerSearch?: () => void
  /** D139: open the Edit structure window. */
  onEditStructure?: () => void
  /** D179: the energy view as the canvas has it (level, type, reference), for the stat strip. */
  energy: CanvasEnergy
  /** The composite level's label, as the energy view's selector shows it. */
  levelLabel: string
  /** D184: an action asked from a right-click menu, the palette or a key. */
  asked?: Request | null
}

/** The nearest ancestor that scrolls (the side panel). */
function scrollParent(element: HTMLElement | null): HTMLElement | null {
  for (let at = element?.parentElement ?? null; at; at = at.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(at).overflowY)) return at
  }
  return null
}

/** D131: "IRC: forward ✓, reverse ✓, end points 1 of 2". */
function ircLine(irc: IrcSummary): string {
  if (irc.count === 0) return 'IRC: none yet'
  const directions = (['forward', 'reverse'] as const).map(
    (direction) => `${direction} ${irc.paths[direction] ? '✓' : '–'}`,
  )
  const ends = (['forward', 'reverse'] as const).filter((direction) => irc.optimizations[direction] > 0).length
  return `IRC: ${directions.join(', ')}, end points ${ends} of 2`
}

/** Everything a transition's end or a "derived from" link can point at, groups aside. */
function nodesAndSpecies(canvas: Canvas): Node[] {
  return [...canvas.nodes, ...canvas.species]
}

/** What a node or free species is called on screen. */
function nodeName(node: Node): string {
  return node.label || (node.kind === 'species' ? 'Untitled species' : 'Untitled node')
}

/** The name of a transition's end, which is a node or a group. */
function endName(canvas: Canvas, id: string): string {
  const node = nodesAndSpecies(canvas).find((other) => other.id === id)
  if (node) return nodeName(node)
  const group = canvas.groups.find((other) => other.id === id)
  return group ? `${group.label || 'Group'} (group)` : 'deleted'
}

/** The transitions that end or start at a node, and those a free species joins or leaves on. */
function transitionsOf(canvas: Canvas, nodeId: string) {
  return {
    incoming: canvas.transitions.filter((transition) => transition.target_id === nodeId),
    outgoing: canvas.transitions.filter((transition) => transition.source_id === nodeId),
    carriedBy: canvas.transitions.filter((transition) =>
      transition.species.some((entry) => entry.species_id === nodeId),
    ),
  }
}

/** What the energy stat says its value is relative to. */
function referenceLabel(canvas: Canvas, referenceId: string | null, isReference: boolean): string {
  if (isReference) return '(reference)'
  const node = nodesAndSpecies(canvas).find((other) => other.id === referenceId)
  if (node) return `(rel. ${nodeName(node)})`
  const group = canvas.groups.find((other) => other.id === referenceId)
  if (group) return `(rel. ${group.label || 'Group'})`
  return '(no reference)'
}

/**
 * D250: the frequency job the stat strip reports: the one the energy view's value was checked by
 * (for E too, which has no thermo calculation), else the node's latest. Null while the
 * calculations are still loading.
 */
function findFrequencyJob(calculations: Calculation[] | null, checkedBy: string | null): Calculation | null {
  if (!calculations) return null
  return (
    calculations.find((calculation) => calculation.id === checkedBy && calculation.result?.imaginary_count != null) ??
    calculations.findLast(
      (calculation) => calculation.type === 'frequency' && calculation.result?.imaginary_count != null,
    ) ??
    null
  )
}

/**
 * Whether the imaginary count is wrong for the role is the backend's warning on that job
 * (W-IMAG-TS, W-IMAG-MIN, D154, D158), or W-TS-NOFREQ when there is no job.
 */
function findFrequencyWarning(node: Node, frequencyJob: Calculation | null) {
  if (!frequencyJob) return node.warnings.find((warning) => warning.code === 'W-TS-NOFREQ')
  return node.warnings.find(
    (warning) => IMAGINARY_WARNINGS.has(warning.code) && warning.calculation_id === frequencyJob.id,
  )
}

/** The few words shown beside a wrong imaginary count. */
function frequencyNote(warningCode: string): string {
  if (warningCode === 'W-IMAG-MIN') return 'minimum expects 0'
  if (warningCode === 'W-TS-NOFREQ') return 'no frequency job'
  return 'TS expects 1'
}

/**
 * The entries of the structure that the ⋯ menu offers to compute with or merge into; none for a
 * record without atoms.
 */
function structureMenuItems(
  node: Node,
  { onRefine, onSinglePoint, onConformerSearch, onMerge }: MoreMenuActions,
): MenuItem[] {
  if (!(node.atom_count > 0)) return []
  const items: MenuItem[] = []
  if (onRefine) {
    items.push({
      label: 'Refine geometry…',
      icon: 'flask',
      title: 'Optimize the structure on this computer (D213)',
      onSelect: onRefine,
    })
  }
  if (onSinglePoint) {
    items.push({
      label: 'Single point on this computer…',
      icon: 'flask',
      title: 'The energy of the structure as it is, with Psi4 on this computer (D240)',
      onSelect: onSinglePoint,
    })
  }
  if (onConformerSearch) {
    items.push({
      label: 'Conformer search (CREST)…',
      icon: 'flask',
      title: 'A CREST conformer search of the structure, on this computer or in a Claude Code cloud session (D318)',
      onSelect: onConformerSearch,
    })
  }
  if (node.kind === 'species' && onMerge) {
    items.push({
      label: 'Merge another species into this one…',
      icon: 'layers',
      title: 'The other free species dissolves into this one; its calculations move onto it (D262)',
      onSelect: onMerge,
    })
  }
  return items
}

/** What the ⋯ menu's entries do. An entry whose action is missing is not offered. */
type MoreMenuActions = {
  onIrc?: () => void
  onRefine?: () => void
  onSinglePoint?: () => void
  onConformerSearch?: () => void
  onMerge?: () => void
  onSplit: () => void
  onDelete: () => void
}

/** The entries of the header's ⋯ menu, top to bottom. */
function moreMenuItems(node: Node, irc: IrcSummary | null, hasBranch: boolean, actions: MoreMenuActions): MenuItem[] {
  const isSpecies = node.kind === 'species'
  const items: MenuItem[] = []
  if (irc && actions.onIrc) {
    items.push({
      label: 'IRC…',
      icon: 'wave',
      detail: ircLine(irc),
      title: 'The IRC’s files, path and end points, in a window of their own',
      onSelect: actions.onIrc,
    })
  }
  items.push(...structureMenuItems(node, actions))
  if (!isSpecies) {
    items.push({
      label: 'Split into branches…',
      icon: 'branch',
      disabled: !hasBranch,
      detail: hasBranch ? undefined : 'Assign a branch first',
      title: 'Create child branches of this node’s branch (FR-BR-02)',
      onSelect: actions.onSplit,
    })
  }
  items.push({
    label: isSpecies ? 'Delete species' : 'Delete node',
    icon: 'trash',
    danger: true,
    onSelect: actions.onDelete,
  })
  return items
}

/**
 * The changes made to the node from this panel (fields, node or free species, restoring an old
 * value), and the error of the last one that failed.
 */
function useNodeEdits(node: Node, onChanged: NodeInspectorProps['onChanged']) {
  const [error, setError] = useState<string | null>(null)

  const update = (fields: NodeFields): Saved =>
    api.updateNode(node.id, fields).then(
      (updated) => {
        setError(null)
        onChanged(updated)
        return true
      },
      (failure: unknown) => {
        setError(errorText(failure))
        return false
      },
    )

  const setKind = (kind: Node['kind']) =>
    api.setNodeKind(node.id, kind).then(
      (updated) => {
        setError(null)
        onChanged(updated, kind === 'species' ? 'Now a free species, listed under Free species.' : 'Now a node on the canvas.')
      },
      (failure: unknown) => setError(errorText(failure)),
    )

  const restore = (entry: HistoryEntry) => {
    if (entry.field === 'kind') {
      void setKind(entry.old_value as Node['kind'])
    } else if (entry.field === 'geometry') {
      // An entry with no old coordinates restores to none (D90).
      const old = entry.old_value as GeometryRows | null
      api.setGeometry(node.id, old ? geometryToXyz(old, node.label) : '').then(
        (result) =>
          onChanged(
            result.node,
            result.derived ? 'The old coordinates were saved as a new derived node.' : undefined,
          ),
        (failure: unknown) => setError(errorText(failure)),
      )
    } else if (entry.field) {
      update({ [entry.field]: entry.old_value } as NodeFields)
    }
  }

  return { error, setError, update, setKind, restore }
}

/** The node's history entries, as many as have been asked for; fetched again when the node
 * changed (`updatedAt`), also by a change that only fetched the canvas again. */
function useNodeHistory(nodeId: string, updatedAt: string, refreshKey: number, setError: (error: string) => void) {
  const [entries, setEntries] = useState<HistoryEntry[]>([])
  const [asked, setAsked] = useState(HISTORY_PAGE)
  useEffect(() => {
    api.history(nodeId, asked).then(setEntries, (failure: unknown) => setError(String(failure)))
  }, [nodeId, updatedAt, refreshKey, asked, setError])
  return { entries, asked, setAsked }
}

/** D131: a TS node's IRC, which never changes the node itself; null until loaded. */
function useIrcSummary(node: Node, refreshKey: number) {
  const isSpecies = node.kind === 'species'
  const [irc, setIrc] = useState<IrcSummary | null>(null)
  useEffect(() => {
    if (!isSpecies) api.ircSummary(node.id).then(setIrc, () => setIrc(null))
  }, [node.id, node.role, isSpecies, refreshKey])
  return irc
}

/** Deleting the node: asking shows what would go with it, which the user then confirms or closes. */
function useDeletePreview(nodeId: string, setError: (error: string) => void) {
  const [preview, setPreview] = useState<NodeDeletePreview | null>(null)
  const ask = () =>
    api.deletePreview(nodeId).then(
      (loaded) => setPreview(loaded),
      (failure: unknown) => setError(String(failure)),
    )
  return { preview, ask, close: () => setPreview(null) }
}

/**
 * The header's ⋯ menu and what it opens: its entries, the delete confirmation and whether the
 * split dialog is up. Deleting and opening the 3D view can also be asked for from outside the panel.
 */
function useNodeMenu({
  node,
  hasBranch,
  irc,
  asked,
  setError,
  onOpen3d,
  ...actions
}: Omit<MoreMenuActions, 'onSplit' | 'onDelete'> & {
  node: Node
  hasBranch: boolean
  irc: IrcSummary | null
  asked?: Request | null
  setError: (error: string) => void
  onOpen3d: () => void
}) {
  const [splitting, setSplitting] = useState(false)
  const deletion = useDeletePreview(node.id, setError)
  useRequest(asked, node.id, (action) => {
    if (action === 'delete') void deletion.ask()
    // The 3D view in its own floating window (D82), as its pop-out button does.
    else if (action === 'open-3d') onOpen3d()
  })
  const items = moreMenuItems(node, irc, hasBranch, {
    ...actions,
    onSplit: () => setSplitting(true),
    onDelete: () => void deletion.ask(),
  })
  return { items, deletion, splitting, closeSplit: () => setSplitting(false) }
}

/** Files dragged onto the panel: whether some are over it, and the handlers for its element. */
function useFileDrop(onDropFiles: (files: File[]) => void) {
  const [dragging, setDragging] = useState(false)
  const handlers = {
    onDragOver: (event: DragEvent) => {
      if (!event.dataTransfer.types.includes('Files')) return
      event.preventDefault()
      event.stopPropagation()
      setDragging(true)
    },
    onDragLeave: () => setDragging(false),
    onDrop: (event: DragEvent) => {
      event.preventDefault()
      event.stopPropagation()
      setDragging(false)
      const files = Array.from(event.dataTransfer.files)
      if (files.length) onDropFiles(files)
    },
  }
  return { dragging, handlers }
}

/**
 * D179: the header's jump bar. It scrolls the panel to a section, and marks the section under the
 * header as the panel scrolls. The caller puts `root` on the panel, `head` on the sticky header
 * and `target(key)` on each section.
 */
function useJumpBar() {
  const root = useRef<HTMLDivElement>(null)
  const head = useRef<HTMLElement>(null)
  const targets = useRef<Partial<Record<JumpKey, HTMLElement | null>>>({})
  const [active, setActive] = useState<JumpKey>('details')
  // The section last jumped to, shown as current while the panel scrolls there and at the end of
  // the scroll when it cannot reach the top; forgotten once the panel is scrolled back up.
  const jumped = useRef<{ key: JumpKey; top: number } | null>(null)

  useEffect(() => {
    const scroller = scrollParent(root.current)
    if (!scroller) return
    const order: JumpKey[] = ['details', 'structure', 'calculations', 'transitions', 'notes', 'history']
    let previous = scroller.scrollTop
    const spy = () => {
      const line = (head.current?.getBoundingClientRect().bottom ?? 0) + 16
      let current: JumpKey = 'details'
      for (const key of order) {
        const element = targets.current[key]
        if (element && element.getBoundingClientRect().top <= line) current = key
      }
      const last = jumped.current
      if (last && scroller.scrollTop < previous && previous >= last.top - 1) jumped.current = null
      else if (last && order.indexOf(last.key) > order.indexOf(current)) current = last.key
      previous = scroller.scrollTop
      setActive(current)
    }
    spy()
    scroller.addEventListener('scroll', spy, { passive: true })
    return () => scroller.removeEventListener('scroll', spy)
  }, [])

  const jump = (key: JumpKey) => {
    const element = targets.current[key]
    const scroller = scrollParent(root.current)
    if (!element || !scroller) return
    const offset = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top
    const wanted = key === 'details' ? 0 : scroller.scrollTop + offset - (head.current?.offsetHeight ?? 0) - 12
    const top = Math.max(0, Math.min(wanted, scroller.scrollHeight - scroller.clientHeight))
    jumped.current = { key, top }
    setActive(key)
    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    scroller.scrollTo({ top, behavior: smooth ? 'smooth' : 'auto' })
    element.focus({ preventScroll: true })
  }

  const target = (key: JumpKey) => (element: HTMLElement | null) => {
    targets.current[key] = element
  }

  return { root, head, active, jump, target }
}

/** A whole-number field, saved on blur or Enter; left empty it saves null. */
function IntField({
  label,
  value,
  min,
  onCommit,
}: {
  label: string
  value: number | null
  min?: number
  onCommit: (value: number | null) => Saved
}) {
  const { text, change, commit } = useField(value === null ? '' : String(value), (draft) =>
    onCommit(draft.trim() === '' ? null : Number.parseInt(draft, 10)),
  )
  const valid = text.trim() === '' || /^[-+]?\d+$/.test(text.trim())
  // An invalid draft stays in the field, neither saved nor dropped.
  const save = () => {
    if (valid) commit()
  }
  return (
    <label className="field">
      <span>{label}</span>
      <input
        inputMode="numeric"
        value={text}
        min={min}
        aria-invalid={!valid}
        onChange={(event) => change(event.target.value)}
        onBlur={save}
        onKeyDown={(event) => {
          if (event.key === 'Enter') save()
        }}
      />
    </label>
  )
}

/** The node's tags, each removable, with a field to add one. */
function Tags({ tags, onChange }: { tags: string[]; onChange: (tags: string[]) => Saved }) {
  const [draft, setDraft] = useState('')
  // Each change builds on the last list sent, not on one loaded before it (D323d).
  const { current, sent, refused } = useSent(tags)
  const set = (next: string[]) => {
    sent(next)
    void onChange(next).then((ok) => {
      if (!ok) refused()
    })
  }
  const add = () => {
    const tag = draft.trim()
    if (tag && !current.includes(tag)) set([...current, tag])
    setDraft('')
  }
  return (
    <div className="field">
      <span>Tags</span>
      <div className="tags">
        {current.map((tag) => (
          <span key={tag} className={`tag${SYSTEM_TAGS.has(tag) ? ' system' : ''}`}>
            {tag}
            <button
              className="tag-remove"
              aria-label={`Remove tag ${tag}`}
              onClick={() => set(current.filter((other) => other !== tag))}
            >
              ×
            </button>
          </span>
        ))}
        <input
          aria-label="New tag"
          placeholder="Add tag"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') add()
          }}
          onBlur={add}
        />
      </div>
    </div>
  )
}

/** The header's first line: the node's name and the main actions on it. */
function NodeTitle({
  node,
  isReference,
  onUseAsReference,
  onImport,
  moreItems,
}: {
  node: Node
  isReference: boolean
  onUseAsReference: () => void
  onImport: () => void
  moreItems: MenuItem[]
}) {
  const isSpecies = node.kind === 'species'
  return (
    <div className="node-title">
      {node.role === 'transition_state' && !isSpecies && (
        <span className="ts-mark" title="Transition state">
          TS
        </span>
      )}
      <h2 title={nodeName(node)}>{nodeName(node)}</h2>
      {isSpecies && <span className="badge species">Free species</span>}
      <span className="spacer" />
      {!isSpecies && (
        <button
          onClick={onUseAsReference}
          disabled={isReference}
          aria-label={isReference ? 'Energy reference' : 'Use as energy reference'}
          title="Energy mode and profiles show values relative to this node (EN-8)"
        >
          <Icon name="target" />
          <span className="node-action-label">{isReference ? 'Reference' : 'Set as reference'}</span>
        </button>
      )}
      <button
        onClick={onImport}
        aria-label={isSpecies ? 'Import onto species…' : 'Import onto node…'}
        title="Import an output file onto this record; or drop it here"
      >
        <Icon name="upload" />
        <span className="node-action-label">Import…</span>
      </button>
      <MoreMenu label={isSpecies ? 'More species actions' : 'More node actions'} items={moreItems} />
    </div>
  )
}

/** What a node without a step of its own is in: none, or its group's (D348). */
function noOwnStepLabel(node: Node, canvas: Canvas): string {
  const inherited = stepOf({ step_id: null, group_id: node.group_id }, canvas.groups)
  const step = canvas.steps.find((other) => other.id === inherited)
  return step ? `From the group: ${step.name || 'Unnamed step'}` : 'No step'
}

/** The header's second line: status, branch, step, formula and counts. */
function NodeMeta({ node, canvas }: { node: Node; canvas: Canvas }) {
  const isSpecies = node.kind === 'species'
  const branch = canvas.branches.find((other) => other.id === node.branch_id)
  const step = canvas.steps.find((other) => other.id === stepOf(node, canvas.groups))
  return (
    <div className="node-meta">
      <span>
        <span className={`status-dot status-${node.status}`} aria-hidden="true" />
        <b>{STATUS_LABEL[node.status]}</b>
      </span>
      {!isSpecies && (
        <span>
          <span className="swatch" style={{ background: branch?.colour ?? 'var(--idle-dot)' }} aria-hidden="true" />
          Branch <b>{branch ? branch.name || 'Unnamed branch' : 'none'}</b>
        </span>
      )}
      {!isSpecies && step && (
        <span>
          Step <b>{step.name || 'Unnamed step'}</b>
          {!node.step_id && ' (from the group)'}
        </span>
      )}
      <span>
        <span>
          <span className="visually-hidden">Formula: </span>
          <b>{node.formula ?? 'No formula'}</b>
        </span>
        <span aria-hidden="true">·</span>
        <span>{node.atom_count} atoms</span>
        <span aria-hidden="true">·</span>
        <span>
          {node.calculation_count} calculation{node.calculation_count === 1 ? '' : 's'}
        </span>
      </span>
    </div>
  )
}

/** The stat for the number of imaginary frequencies, marked when it is wrong for the node's role. */
function FrequencyStat({ node, frequencyJob, loading }: { node: Node; frequencyJob: Calculation | null; loading: boolean }) {
  const warning = findFrequencyWarning(node, frequencyJob)
  const missing = loading ? 'Loading the calculations…' : 'No frequency job on this node'
  const source = frequencyJob ? `From the frequency job at ${frequencyJob.composite_label}` : missing
  return (
    <div title={warning?.message ?? source}>
      <dt>Imaginary freq.</dt>
      <dd className={`stat-value small-value${warning ? ' warn' : ''}`}>
        {frequencyJob?.result?.imaginary_count ?? <span className="stat-missing">—</span>}
        {warning && (
          <>
            {' '}
            ⚠{' '}
            <span className="stat-note">{frequencyNote(warning.code)}</span>
          </>
        )}
      </dd>
    </div>
  )
}

/** What the header's numbers are worked out from. */
type StatInputs = {
  node: Node
  canvas: Canvas
  energy: CanvasEnergy
  /** The node's energy as its card on the canvas shows it. */
  relative: ReturnType<typeof cardEnergy>
  levelLabel: string
  isReference: boolean
  settings: Settings | null
  /** Null until the list of calculations has loaded them. */
  calculations: Calculation[] | null
}

/** The stat for the node's energy relative to the reference. */
function RelativeStat({ canvas, energy, relative, isReference, settings }: StatInputs) {
  const unit = settings?.energy_unit ?? 'kcal/mol'
  return (
    <div title={relative?.title ?? 'No energies yet'}>
      <dt>
        {relative?.type ?? `Δ${energy.type}`}{' '}
        {referenceLabel(canvas, energy.referenceId, isReference)}
      </dt>
      <dd className="stat-value">
        {relative?.value != null ? (
          <>
            {minus(relative.value)} <span className="stat-unit">{unit}</span>
          </>
        ) : (
          <span className="stat-missing">—</span>
        )}
      </dd>
    </div>
  )
}

/** The stat for the energy itself, in hartree, at the energy view's level. */
function LevelStat({ node, energy, levelLabel }: StatInputs) {
  const value = energy.view?.values[node.id] ?? null
  return (
    <div className="stat-wide" title={value ? (value.message ?? levelLabel) : 'No energies yet'}>
      <dt>
        {energy.view ? (
          <>
            {energy.type} ({levelLabel})
          </>
        ) : (
          'Energy'
        )}
      </dt>
      <dd className="stat-value small-value mono">
        {value?.value != null ? minus(hartree(value.value, 8)) : <span className="stat-missing">—</span>}
      </dd>
    </div>
  )
}

/** D179: the stat strip: relative energy (not for a free species), imaginary count and energy. */
function NodeStats(stats: StatInputs) {
  const { node, energy, calculations } = stats
  const isSpecies = node.kind === 'species'
  const value = energy.view?.values[node.id] ?? null
  const checkedBy = value ? (value.check_calculation_id ?? value.thermo_calculation_id) : null
  return (
    <dl className={`node-stats${isSpecies ? ' species' : ''}`} aria-label="Energies">
      {!isSpecies && <RelativeStat {...stats} />}
      <FrequencyStat node={node} frequencyJob={findFrequencyJob(calculations, checkedBy)} loading={calculations === null} />
      <LevelStat {...stats} />
    </dl>
  )
}

/** D179: the links that scroll the panel to each section, with counts where they help. */
function JumpBar({
  node,
  transitionCount,
  jumpBar,
}: {
  node: Node
  transitionCount: number
  jumpBar: ReturnType<typeof useJumpBar>
}) {
  const jumps: { key: JumpKey; label: string; count?: number }[] = [
    { key: 'details', label: 'Details' },
    { key: 'structure', label: '3D & xyz' },
    { key: 'calculations', label: 'Calculations', count: node.calculation_count },
    { key: 'transitions', label: 'Transitions', count: transitionCount },
    { key: 'notes', label: 'Notes' },
    { key: 'history', label: 'History' },
  ]
  return (
    <nav className="jump-bar" aria-label="Sections">
      {jumps.map((section) => (
        <a
          key={section.key}
          href={`#node-${section.key}`}
          aria-current={jumpBar.active === section.key ? 'location' : undefined}
          onClick={(event) => {
            event.preventDefault()
            jumpBar.jump(section.key)
          }}
        >
          {section.label}
          {section.count !== undefined && <span className="count">{section.count}</span>}
        </a>
      ))}
    </nav>
  )
}

/** D179: the sticky header: what the node is, with its numbers first, and the jump bar. */
function NodeHeader({
  onUseAsReference,
  onImport,
  moreItems,
  jumpBar,
  ...stats
}: StatInputs & {
  onUseAsReference: () => void
  onImport: () => void
  moreItems: MenuItem[]
  jumpBar: ReturnType<typeof useJumpBar>
}) {
  const { node, canvas, isReference } = stats
  const { incoming, outgoing, carriedBy } = transitionsOf(canvas, node.id)
  const transitionCount = node.kind === 'species' ? carriedBy.length : incoming.length + outgoing.length
  return (
    <header className="node-head" ref={jumpBar.head}>
      <NodeTitle
        node={node}
        isReference={isReference}
        onUseAsReference={onUseAsReference}
        onImport={onImport}
        moreItems={moreItems}
      />
      <NodeMeta node={node} canvas={canvas} />
      <NodeStats {...stats} />
      <JumpBar node={node} transitionCount={transitionCount} jumpBar={jumpBar} />
    </header>
  )
}

/** The warnings about the node, if there are any. */
function Warnings({ warnings }: { warnings: Node['warnings'] }) {
  if (warnings.length === 0) return null
  return (
    <ul className="warnings" aria-label="Warnings">
      {warnings.map((warning, i) => (
        <li key={i}>
          <span className="badge warn">{warning.code}</span> {warning.message}
        </li>
      ))}
    </ul>
  )
}

/** The links to the node this one was derived from, those derived from it, and its group. */
function NodeFacts({
  node,
  canvas,
  onSelect,
  onSelectGroup,
}: {
  node: Node
  canvas: Canvas
  onSelect: (id: string) => void
  onSelectGroup: (id: string) => void
}) {
  const nodes = nodesAndSpecies(canvas)
  const parent = node.derived_from_id ? nodes.find((other) => other.id === node.derived_from_id) : null
  const children = nodes.filter((other) => other.derived_from_id === node.id)
  const group = canvas.groups.find((other) => other.id === node.group_id)
  const originBranch = canvas.branches.find((other) => other.id === node.origin_branch_id)
  if (!(node.derived_from_id || children.length > 0 || group)) return null
  return (
    <div className="facts">
      {node.derived_from_id && (
        <span>
          Derived from{' '}
          {parent ? (
            <button className="link" onClick={() => onSelect(parent.id)}>
              {nodeName(parent)}
            </button>
          ) : (
            <em>a deleted node</em>
          )}
        </span>
      )}
      {children.length > 0 && (
        <span>
          Derived nodes:{' '}
          {children.map((child, i) => (
            <span key={child.id}>
              {i > 0 && ', '}
              <button className="link" onClick={() => onSelect(child.id)}>
                {nodeName(child)}
              </button>
            </span>
          ))}
        </span>
      )}
      {group && (
        <span>
          Member of{' '}
          <button className="link" onClick={() => onSelectGroup(group.id)}>
            {group.label || 'a group'}
          </button>
          {group.representative_id === node.id && <strong> (representative)</strong>}
          {originBranch && originBranch.id !== node.branch_id && <> · came from {originBranch.name || 'a branch'}</>}
        </span>
      )}
    </div>
  )
}

/** The branch chooser, with a button that opens the chosen branch. */
function BranchField({
  node,
  canvas,
  update,
  onSelectBranch,
}: {
  node: Node
  canvas: Canvas
  update: (fields: NodeFields) => Saved
  onSelectBranch: (id: string) => void
}) {
  const branch = canvas.branches.find((other) => other.id === node.branch_id)
  return (
    <div className="field">
      <span>Branch</span>
      <span className="field-with-action">
        <select
          aria-label="Branch"
          value={node.branch_id ?? ''}
          onChange={(event) => update({ branch_id: event.target.value || null })}
        >
          <option value="">No branch</option>
          {canvas.branches.map((option) => (
            <option key={option.id} value={option.id}>
              {option.name || 'Unnamed branch'}
            </option>
          ))}
        </select>
        {branch && (
          <button className="small" onClick={() => onSelectBranch(branch.id)} aria-label="Open branch">
            ↗
          </button>
        )}
      </span>
    </div>
  )
}

/**
 * D179: the node's editable fields in two columns: Status|Role, Step|Branch, Charge|Multiplicity.
 * A free species has no role, step or branch.
 */
function DetailsFields({
  node,
  canvas,
  update,
  onSelectBranch,
}: {
  node: Node
  canvas: Canvas
  update: (fields: NodeFields) => Saved
  onSelectBranch: (id: string) => void
}) {
  const isSpecies = node.kind === 'species'
  return (
    <section className="fields two-column" aria-label="Details">
      <div className="wide">
        <TextField key={node.id} label="Label" value={node.label} onCommit={(label) => update({ label })} />
      </div>
      <label className={`field${isSpecies ? ' wide' : ''}`}>
        <span>Status</span>
        <select value={node.status} onChange={(event) => update({ status: event.target.value as Node['status'] })}>
          {STATUSES.map((status) => (
            <option key={status.value} value={status.value}>
              {status.label}
            </option>
          ))}
        </select>
      </label>
      {!isSpecies && (
        <label className="field">
          <span>Role</span>
          <select value={node.role} onChange={(event) => update({ role: event.target.value as Node['role'] })}>
            {ROLES.map((role) => (
              <option key={role.value} value={role.value}>
                {role.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {!isSpecies && (
        <label className="field">
          <span>Step</span>
          <select value={node.step_id ?? ''} onChange={(event) => update({ step_id: event.target.value || null })}>
            <option value="">{noOwnStepLabel(node, canvas)}</option>
            {canvas.steps.map((step) => (
              <option key={step.id} value={step.id}>
                {step.name || 'Unnamed step'}
              </option>
            ))}
          </select>
        </label>
      )}
      {!isSpecies && <BranchField node={node} canvas={canvas} update={update} onSelectBranch={onSelectBranch} />}
      <IntField key={`c-${node.id}`} label="Charge" value={node.charge} onCommit={(charge) => update({ charge })} />
      <IntField
        key={`m-${node.id}`}
        label="Multiplicity"
        value={node.multiplicity}
        min={1}
        onCommit={(multiplicity) => update({ multiplicity })}
      />
      <div className="wide">
        <Tags tags={node.tags} onChange={(tags) => update({ tags })} />
      </div>
    </section>
  )
}

/** The "Details" section: the node's links to others, then its editable fields. */
function DetailsSection({
  jumpRef,
  node,
  canvas,
  update,
  onSelect,
  onSelectGroup,
  onSelectBranch,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  canvas: Canvas
  update: (fields: NodeFields) => Saved
  onSelect: (id: string) => void
  onSelectGroup: (id: string) => void
  onSelectBranch: (id: string) => void
}) {
  return (
    <div className="jump-target" id="node-details" ref={jumpRef} tabIndex={-1}>
      <NodeFacts node={node} canvas={canvas} onSelect={onSelect} onSelectGroup={onSelectGroup} />
      <DetailsFields node={node} canvas={canvas} update={update} onSelectBranch={onSelectBranch} />
    </div>
  )
}

/**
 * The "3D & xyz" section: the 3D view with its step movie and vibrations, the coordinates, and
 * the sterics.
 */
function StructureSection({
  jumpRef,
  node,
  canvas,
  refreshKey,
  settings,
  servers,
  poppedOut,
  setPoppedOut,
  update,
  onChanged,
  onEditStructure,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  canvas: Canvas
  refreshKey: number
  settings: Settings | null
  servers: RemoteServer[]
  poppedOut: boolean
  setPoppedOut: (popped: boolean) => void
  update: (fields: NodeFields) => Saved
  onChanged: NodeInspectorProps['onChanged']
  onEditStructure?: () => void
}) {
  const [vibration, setVibration] = useState<{ xyz: string } | null>(null)
  // D101: the movie of an optimization's structures; choosing one stops a vibration (the
  // vibration picker is started afresh), and choosing a vibration stops the movie.
  const [movie, setMovie] = useState<Movie | null>(null)
  const [vibrationPicker, setVibrationPicker] = useState(0)
  const isSpecies = node.kind === 'species'
  return (
    <div className="jump-target column" id="node-structure" ref={jumpRef} tabIndex={-1}>
      <PopOut popped={poppedOut} title={`3D view: ${nodeName(node)}`} onDock={() => setPoppedOut(false)}>
        <Viewer3D
          models={node.xyz ? [{ xyz: node.xyz }] : []}
          vibration={vibration}
          rotation={node.view_rotation}
          onSaveRotation={isSpecies ? undefined : (view_rotation) => update({ view_rotation })}
          corner={<PopOutButton popped={poppedOut} onClick={() => setPoppedOut(!poppedOut)} />}
          trajectory={movie}
          below={
            <StepMovie
              nodeId={node.id}
              refreshKey={refreshKey}
              settings={settings}
              vibrating={vibration !== null}
              onShow={setMovie}
              onStart={() => setVibrationPicker((picker) => picker + 1)}
              onUsed={(used, derived, structure) =>
                onChanged(
                  used,
                  derived
                    ? `Structure ${structure} saved as a new node derived from “${nodeName(node)}”.`
                    : `The node's geometry is now structure ${structure}.`,
                )
              }
              onTrimmed={(trimmed, notice) => onChanged(trimmed, notice)}
            />
          }
        />
      </PopOut>
      <Vibrations key={vibrationPicker} nodeId={node.id} refreshKey={refreshKey} onChange={setVibration} />
      <XyzEditor
        key={node.id}
        node={node}
        servers={servers}
        onEdit={onEditStructure}
        onSaved={(saved, derived) =>
          onChanged(saved, derived ? `Saved as a new node derived from “${nodeName(node)}”.` : undefined)
        }
      />
      <StericsSection node={node} nodes={nodesAndSpecies(canvas)} />
    </div>
  )
}

/** The calculations on the node, under its IRC line if it has one to show. */
function CalculationsSection({
  jumpRef,
  node,
  irc,
  refreshKey,
  onRefresh,
  onLoaded,
  onFixMode,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  irc: IrcSummary | null
  refreshKey: number
  onRefresh: () => void
  onLoaded: (calculations: Calculation[]) => void
  onFixMode?: (job: LocalJob) => void
}) {
  return (
    <section aria-label="Calculations section" className="jump-target" id="node-calculations" ref={jumpRef} tabIndex={-1}>
      <h3>Calculations</h3>
      {/* D131: a TS node's IRC, which never changes the node itself, is one line here (IRC… is in ⋯) */}
      {irc && (
        <p className="irc-status small muted" aria-label="IRC">
          {ircLine(irc)}
        </p>
      )}
      <CalculationList
        nodeId={node.id}
        refreshKey={refreshKey}
        onChanged={onRefresh}
        onLoaded={onLoaded}
        minimum={node.role !== 'transition_state'}
        onFixMode={onFixMode}
      />
    </section>
  )
}

/** The transitions a free species joins or leaves on. */
function CarryingTransitions({
  speciesId,
  canvas,
  onSelectTransition,
}: {
  speciesId: string
  canvas: Canvas
  onSelectTransition: (id: string) => void
}) {
  const { carriedBy } = transitionsOf(canvas, speciesId)
  if (carriedBy.length === 0) {
    return <p className="muted">No transition yet. Select a transition to add this species as joining or leaving.</p>
  }
  return (
    <ul className="plain transitions">
      {carriedBy.map((transition) => {
        const entry = transition.species.find((species) => species.species_id === speciesId)!
        return (
          <li key={transition.id}>
            <button className="link" onClick={() => onSelectTransition(transition.id)}>
              {endName(canvas, transition.source_id)} → {endName(canvas, transition.target_id)}
            </button>
            <span className={`chip species-${entry.direction}`}>{speciesChip(entry)}</span>
          </li>
        )
      })}
    </ul>
  )
}

/** The transitions into and out of a node. */
function OwnTransitions({
  nodeId,
  canvas,
  onSelectTransition,
}: {
  nodeId: string
  canvas: Canvas
  onSelectTransition: (id: string) => void
}) {
  const { incoming, outgoing } = transitionsOf(canvas, nodeId)
  if (incoming.length + outgoing.length === 0) {
    return <p className="muted">None. Drag from a node’s right handle to another node on the canvas.</p>
  }
  return (
    <ul className="plain transitions">
      {[...incoming, ...outgoing].map((transition) => (
        <li key={transition.id}>
          <button className="link" onClick={() => onSelectTransition(transition.id)}>
            {transition.target_id === nodeId
              ? `from ${endName(canvas, transition.source_id)}`
              : `to ${endName(canvas, transition.target_id)}`}
          </button>
          {transition.direct && <span className="no-ts">no TS</span>}
          <span className={`status status-${transition.status}`}>
            {STATUSES.find((status) => status.value === transition.status)?.label}
          </span>
        </li>
      ))}
    </ul>
  )
}

/**
 * The "Transitions" section. It also turns a free species into a node and back, which is offered
 * only while no transition would be affected, and shows the path or scan an edge was made from.
 */
function TransitionsSection({
  jumpRef,
  node,
  canvas,
  settings,
  update,
  setKind,
  onChanged,
  onSelectTransition,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  canvas: Canvas
  settings: Settings | null
  update: (fields: NodeFields) => Saved
  setKind: (kind: Node['kind']) => void
  onChanged: NodeInspectorProps['onChanged']
  onSelectTransition: (id: string) => void
}) {
  const isSpecies = node.kind === 'species'
  const { incoming, outgoing, carriedBy } = transitionsOf(canvas, node.id)
  const inGroup = canvas.groups.some((group) => group.id === node.group_id)
  const makeNodeTitle = carriedBy.length
    ? 'Remove it from its transitions first'
    : 'Draw it on the canvas as an ordinary node (D69)'
  return (
    <div className="jump-target column" id="node-transitions" ref={jumpRef} tabIndex={-1}>
      {isSpecies ? (
        <section aria-label="Transitions">
          <div className="section-head">
            <h3>Joins or leaves on</h3>
            <button disabled={carriedBy.length > 0} title={makeNodeTitle} onClick={() => setKind('node')}>
              Make it a node
            </button>
          </div>
          <CarryingTransitions speciesId={node.id} canvas={canvas} onSelectTransition={onSelectTransition} />
          <SpeciesConcentration node={node} settings={settings} onSave={update} />
        </section>
      ) : (
        <section aria-label="Transitions">
          <div className="section-head">
            <h3>Transitions</h3>
            {incoming.length + outgoing.length === 0 && !inGroup && (
              <button
                title="A substrate or fragment that joins or leaves on a transition; kept off the canvas (D69)"
                onClick={() => setKind('species')}
              >
                Make it a free species
              </button>
            )}
          </div>
          <OwnTransitions nodeId={node.id} canvas={canvas} onSelectTransition={onSelectTransition} />
        </section>
      )}
      {!isSpecies && (node.path_edge_id || node.scan_path) && (
        <PathEdgeSection node={node} canvas={canvas} onChanged={onChanged} onSelectTransition={onSelectTransition} />
      )}
    </div>
  )
}

/** The node's notes field and, for a node on the canvas, the notes pinned to its card. */
function NotesSection({
  jumpRef,
  node,
  canvas,
  update,
  onEditNote,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  canvas: Canvas
  update: (fields: NodeFields) => Saved
  onEditNote: (noteId: string | null) => void
}) {
  return (
    <div className="jump-target column" id="node-notes" ref={jumpRef} tabIndex={-1}>
      <Notes key={node.id} record={node.id} notes={node.notes} onSave={(notes) => update({ notes })} />
      {node.kind !== 'species' && (
        <PinnedNotesSection
          notes={canvas.notes.filter((note) => note.node_id === node.id)}
          onAdd={() => onEditNote(null)}
          onEdit={onEditNote}
        />
      )}
    </div>
  )
}

/** The node's history, and the dialog that undoes an import or a merge chosen from it. */
function HistorySection({
  jumpRef,
  node,
  canvas,
  history,
  onRestore,
  onChanged,
  onDeleted,
}: {
  jumpRef: (element: HTMLElement | null) => void
  node: Node
  canvas: Canvas
  history: ReturnType<typeof useNodeHistory>
  onRestore: (entry: HistoryEntry) => void
  onChanged: NodeInspectorProps['onChanged']
  onDeleted: () => void
}) {
  const [undoing, setUndoing] = useState<HistoryEntry | null>(null)
  return (
    <>
      <section aria-label="Node history" className="jump-target" id="node-history" ref={jumpRef} tabIndex={-1}>
        <h3>History of this node</h3>
        <HistoryList
          entries={history.entries}
          names={recordNames(canvas)}
          onRestore={onRestore}
          onUndo={setUndoing}
          older={{ asked: history.asked, ask: history.setAsked }}
        />
      </section>

      {undoing && undoing.undo === 'node_merge' && (
        <UndoNodeMergeDialog
          entry={undoing}
          onClose={() => setUndoing(null)}
          onDone={(result) => {
            setUndoing(null)
            onChanged(node, `Undid the merge: “${result.from_label}” is back.`)
          }}
        />
      )}

      {undoing && undoing.undo !== 'node_merge' && (
        <UndoImportDialog
          entry={undoing}
          onClose={() => setUndoing(null)}
          onDone={(result) => {
            setUndoing(null)
            // D102: undoing the import that made this node deletes it.
            if (result.files.some((file) => file.deleted.some((record) => record.id === node.id))) onDeleted()
            else onChanged(node, `Undid the import of ${result.files.map((file) => file.file).join(', ')}.`)
          }}
        />
      )}
    </>
  )
}

/** Asks to confirm deleting the node, listing what goes with it and what only loses it. */
function DeleteNodeDialog({
  node,
  canvas,
  preview,
  onClose,
  onDeleted,
}: {
  node: Node
  canvas: Canvas
  preview: NodeDeletePreview
  onClose: () => void
  onDeleted: () => void
}) {
  const isSpecies = node.kind === 'species'
  const pinnedCount = canvas.notes.filter((note) => note.node_id === node.id).length
  return (
    <ConfirmDialog
      title={isSpecies ? 'Delete species?' : 'Delete node?'}
      action={() => api.deleteNode(node.id)}
      onDone={() => {
        onClose()
        onDeleted()
      }}
      onClose={onClose}
    >
      <p>This deletes:</p>
      <ul>
        <li>
          the {isSpecies ? 'free species' : 'node'} “{nodeName(node)}”
        </li>
        <li>
          {preview.calculations} calculation{preview.calculations === 1 ? '' : 's'}{' '}
          on it
        </li>
        <li>
          {preview.transitions.length} transition{preview.transitions.length === 1 ? '' : 's'}
          {preview.transitions.length > 0 && ':'}
          {preview.transitions.length > 0 && (
            <ul aria-label="Transitions deleted with the node">
              {preview.transitions.map((transition) => (
                <li key={transition.id}>
                  {endName(canvas, transition.source_id)} → {endName(canvas, transition.target_id)}
                </li>
              ))}
            </ul>
          )}
        </li>
        {node.notes.trim() && <li>the text in its Notes field</li>}
        {pinnedCount > 0 && (
          <li>
            {pinnedCount} note{pinnedCount === 1 ? '' : 's'} pinned to its card
          </li>
        )}
      </ul>
      {preview.species_on.length > 0 && (
        <>
          <p>It is taken off these transitions, which stay:</p>
          <ul aria-label="Transitions the species is taken off">
            {preview.species_on.map((transition) => (
              <li key={transition.id}>
                {endName(canvas, transition.source_id)} → {endName(canvas, transition.target_id)}
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="muted">No other transition is changed.</p>
      <p>
        <strong>This cannot be undone.</strong> The history keeps a record of the deletion, but nothing can be brought
        back from it.
      </p>
    </ConfirmDialog>
  )
}

/** The dialog that creates child branches of the node's branch, and reports what it created. */
function NodeSplitDialog({
  node,
  canvas,
  onClose,
  onChanged,
}: {
  node: Node
  canvas: Canvas
  onClose: () => void
  onChanged: NodeInspectorProps['onChanged']
}) {
  const branch = canvas.branches.find((other) => other.id === node.branch_id)
  if (!branch) return null
  return (
    <SplitDialog
      node={node}
      branch={branch}
      onClose={onClose}
      onDone={(created) => {
        onClose()
        onChanged(node, `Created ${created.map((other) => other.name || 'a branch').join(' and ')}.`)
      }}
    />
  )
}

/**
 * The side panel for a selected node or free species: a sticky header with its numbers, then one
 * section per entry of the jump bar.
 */
export function NodeInspector({
  node,
  canvas,
  refreshKey,
  onChanged,
  onSelect,
  onSelectGroup,
  onSelectBranch,
  onSelectTransition,
  onDeleted,
  onImport,
  onDropFiles,
  onRefresh,
  isReference,
  onUseAsReference,
  onEditNote,
  settings,
  servers = [],
  onIrc,
  onRefine,
  onMerge,
  onFixMode,
  onSinglePoint,
  onConformerSearch,
  onEditStructure,
  energy,
  levelLabel,
  asked,
}: NodeInspectorProps) {
  // D69: a free species has no step, branch, group or edges; transitions list it instead.
  const isSpecies = node.kind === 'species'
  const drop = useFileDrop(onDropFiles)
  const [poppedOut, setPoppedOut] = usePopOut()
  // D179: the calculations as the list below loaded them (null until then).
  const [calculations, setCalculations] = useState<Calculation[] | null>(null)
  const jumpBar = useJumpBar()
  const edits = useNodeEdits(node, onChanged)
  const history = useNodeHistory(node.id, node.updated_at, refreshKey, edits.setError)
  const irc = useIrcSummary(node, refreshKey)
  // Only a node that is a TS or already has IRC files says anything about IRC.
  const shownIrc = !isSpecies && irc && (irc.is_ts || irc.count > 0) ? irc : null
  const menu = useNodeMenu({
    node,
    hasBranch: canvas.branches.some((branch) => branch.id === node.branch_id),
    irc: shownIrc,
    asked,
    setError: edits.setError,
    onOpen3d: () => setPoppedOut(true),
    onIrc,
    onRefine,
    onSinglePoint,
    onConformerSearch,
    onMerge,
  })

  const relative = cardEnergy(energy, node.id)
  // D299: the node's own warnings and those of the value shown at the energy level, as the card
  // shows them.
  const shownWarnings = [...node.warnings, ...levelWarnings(node.warnings, relative)]

  return (
    <div
      ref={jumpBar.root}
      className={`inspector node-inspector${drop.dragging ? ' dragging' : ''}`}
      aria-label="Node inspector"
      {...drop.handlers}
    >
      <NodeHeader
        node={node}
        canvas={canvas}
        energy={energy}
        relative={relative}
        levelLabel={levelLabel}
        isReference={isReference}
        settings={settings}
        calculations={calculations}
        onUseAsReference={onUseAsReference}
        onImport={onImport}
        moreItems={menu.items}
        jumpBar={jumpBar}
      />
      {edits.error && (
        <p role="alert" className="error">
          {edits.error}
        </p>
      )}

      <Warnings warnings={shownWarnings} />

      <DetailsSection
        jumpRef={jumpBar.target('details')}
        node={node}
        canvas={canvas}
        update={edits.update}
        onSelect={onSelect}
        onSelectGroup={onSelectGroup}
        onSelectBranch={onSelectBranch}
      />

      <StructureSection
        jumpRef={jumpBar.target('structure')}
        node={node}
        canvas={canvas}
        refreshKey={refreshKey}
        settings={settings}
        servers={servers}
        poppedOut={poppedOut}
        setPoppedOut={setPoppedOut}
        update={edits.update}
        onChanged={onChanged}
        onEditStructure={onEditStructure}
      />

      <CalculationsSection
        jumpRef={jumpBar.target('calculations')}
        node={node}
        irc={shownIrc}
        refreshKey={refreshKey}
        onRefresh={onRefresh}
        onLoaded={setCalculations}
        onFixMode={onFixMode}
      />

      <ReportedSection node={node} onChanged={onRefresh} />

      <NodeHandover nodeId={node.id} refreshKey={refreshKey} />

      <TransitionsSection
        jumpRef={jumpBar.target('transitions')}
        node={node}
        canvas={canvas}
        settings={settings}
        update={edits.update}
        setKind={edits.setKind}
        onChanged={onChanged}
        onSelectTransition={onSelectTransition}
      />

      <NotesSection
        jumpRef={jumpBar.target('notes')}
        node={node}
        canvas={canvas}
        update={edits.update}
        onEditNote={onEditNote}
      />

      <HistorySection
        jumpRef={jumpBar.target('history')}
        node={node}
        canvas={canvas}
        history={history}
        onRestore={edits.restore}
        onChanged={onChanged}
        onDeleted={onDeleted}
      />

      {menu.deletion.preview && (
        <DeleteNodeDialog
          node={node}
          canvas={canvas}
          preview={menu.deletion.preview}
          onClose={menu.deletion.close}
          onDeleted={onDeleted}
        />
      )}
      {menu.splitting && (
        <NodeSplitDialog node={node} canvas={canvas} onClose={menu.closeSplit} onChanged={onChanged} />
      )}
    </div>
  )
}
