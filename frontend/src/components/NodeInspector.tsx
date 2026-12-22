import { useEffect, useRef, useState } from 'react'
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
import { errorText, hartree } from '../util'
import { useRequest, type Request } from '../commands'

const SYSTEM_TAGS = new Set(['optimization-incomplete'])

/** D154, D158: the backend's warnings that a frequency job's imaginary count is wrong for the role. */
const IMAGINARY_WARNINGS = new Set(['W-IMAG-TS', 'W-IMAG-MIN'])

/** D179: the sections the header's jump bar scrolls to, in the panel's order. */
type JumpKey = 'details' | 'structure' | 'calculations' | 'transitions' | 'notes' | 'history'

/** The nearest ancestor that scrolls (the side panel). */
function scrollParent(element: HTMLElement | null): HTMLElement | null {
  for (let at = element?.parentElement ?? null; at; at = at.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(at).overflowY)) return at
  }
  return null
}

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
              onClick={() => set(current.filter((t) => t !== tag))}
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

/** D131: "IRC: forward ✓, reverse ✓, end points 1 of 2". */
function ircLine(irc: IrcSummary): string {
  if (irc.count === 0) return 'IRC: none yet'
  const directions = (['forward', 'reverse'] as const).map((d) => `${d} ${irc.paths[d] ? '✓' : '–'}`)
  const ends = (['forward', 'reverse'] as const).filter((d) => irc.optimizations[d] > 0).length
  return `IRC: ${directions.join(', ')}, end points ${ends} of 2`
}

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
}: {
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
}) {
  const nodes = [...canvas.nodes, ...canvas.species]
  // D69: a free species has no step, branch, group or edges; transitions list it instead.
  const isSpecies = node.kind === 'species'
  const pinnedNotes = canvas.notes.filter((n) => n.node_id === node.id)
  const [dragging, setDragging] = useState(false)
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [historyAsked, setHistoryAsked] = useState(HISTORY_PAGE)
  const [error, setError] = useState<string | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<NodeDeletePreview | null>(null)
  const [splitting, setSplitting] = useState(false)
  const [vibration, setVibration] = useState<{ xyz: string } | null>(null)
  // D101: the movie of an optimization's structures; choosing one stops a vibration (the
  // vibration picker is started afresh), and choosing a vibration stops the movie.
  const [movie, setMovie] = useState<Movie | null>(null)
  const [vibrationPicker, setVibrationPicker] = useState(0)
  const [poppedOut, setPoppedOut] = usePopOut()
  const [undoing, setUndoing] = useState<HistoryEntry | null>(null)
  // D179: the calculations as the list below loaded them (null until then).
  const [calculations, setCalculations] = useState<Calculation[] | null>(null)
  const root = useRef<HTMLDivElement>(null)
  const head = useRef<HTMLElement>(null)
  const targets = useRef<Partial<Record<JumpKey, HTMLElement | null>>>({})
  const [active, setActive] = useState<JumpKey>('details')
  // The section last jumped to, shown as current while the panel scrolls there and at the end of
  // the scroll when it cannot reach the top; forgotten once the panel is scrolled back up.
  const jumped = useRef<{ key: JumpKey; top: number } | null>(null)

  // D179: the jump bar marks the section under the header as the panel scrolls.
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

  useEffect(() => {
    api.history(node.id, historyAsked).then(setHistory, (err: unknown) => setError(String(err)))
  }, [node.id, refreshKey, historyAsked])

  // D131: a TS node's IRC, which never changes the node itself, is one line here.
  const [irc, setIrc] = useState<IrcSummary | null>(null)
  useEffect(() => {
    if (!isSpecies) api.ircSummary(node.id).then(setIrc, () => setIrc(null))
  }, [node.id, node.role, isSpecies, refreshKey])

  const update = (fields: NodeFields): Saved =>
    api.updateNode(node.id, fields).then(
      (updated) => {
        setError(null)
        onChanged(updated)
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )

  const setKind = (kind: Node['kind']) =>
    api.setNodeKind(node.id, kind).then(
      (updated) => {
        setError(null)
        onChanged(updated, kind === 'species' ? 'Now a free species, listed under Free species.' : 'Now a node on the canvas.')
      },
      (err: unknown) => setError(errorText(err)),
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
        (err: unknown) => setError(errorText(err)),
      )
    } else if (entry.field) {
      update({ [entry.field]: entry.old_value } as NodeFields)
    }
  }

  const parent = node.derived_from_id ? nodes.find((n) => n.id === node.derived_from_id) : null
  const children = nodes.filter((n) => n.derived_from_id === node.id)
  const name = (n: Node) => n.label || (n.kind === 'species' ? 'Untitled species' : 'Untitled node')
  const branch = canvas.branches.find((b) => b.id === node.branch_id)
  const step = canvas.steps.find((s) => s.id === node.step_id)
  const group = canvas.groups.find((g) => g.id === node.group_id)
  const originBranch = canvas.branches.find((b) => b.id === node.origin_branch_id)
  const endName = (id: string) => {
    const other = nodes.find((n) => n.id === id)
    if (other) return name(other)
    const g = canvas.groups.find((x) => x.id === id)
    return g ? `${g.label || 'Group'} (group)` : 'deleted'
  }
  const incoming = canvas.transitions.filter((t) => t.target_id === node.id)
  const outgoing = canvas.transitions.filter((t) => t.source_id === node.id)
  const carriedBy = canvas.transitions.filter((t) => t.species.some((s) => s.species_id === node.id))

  // D179: the stat strip. D250: the frequency job is the one the energy view's value was checked
  // by (for E too, which has no thermo calculation), else the node's latest; whether its count
  // is wrong for the role is the backend's warning on it (W-IMAG-TS, W-IMAG-MIN, D154, D158), or
  // W-TS-NOFREQ when there is none.
  const value = energy.view?.values[node.id] ?? null
  const checkedBy = value ? (value.check_calculation_id ?? value.thermo_calculation_id) : null
  const frequencyJob = calculations
    ? (calculations.find((c) => c.id === checkedBy && c.result?.imaginary_count != null) ??
      calculations.findLast((c) => c.type === 'frequency' && c.result?.imaginary_count != null) ??
      null)
    : null
  const frequencyWarning = frequencyJob
    ? node.warnings.find((w) => IMAGINARY_WARNINGS.has(w.code) && w.calculation_id === frequencyJob.id)
    : node.warnings.find((w) => w.code === 'W-TS-NOFREQ')
  const relative = cardEnergy(energy, node.id)
  // D299: and those of the value shown at the energy level, as the card shows them.
  const shownWarnings = [...node.warnings, ...levelWarnings(node.warnings, relative)]
  const referenceNode = nodes.find((n) => n.id === energy.referenceId)
  const referenceGroup = canvas.groups.find((g) => g.id === energy.referenceId)
  const referenceName = referenceNode ? name(referenceNode) : referenceGroup ? referenceGroup.label || 'Group' : null
  const unit = settings?.energy_unit ?? 'kcal/mol'

  const transitionCount = isSpecies ? carriedBy.length : incoming.length + outgoing.length
  const jumps: { key: JumpKey; label: string; count?: number }[] = [
    { key: 'details', label: 'Details' },
    { key: 'structure', label: '3D & xyz' },
    { key: 'calculations', label: 'Calculations', count: node.calculation_count },
    { key: 'transitions', label: 'Transitions', count: transitionCount },
    { key: 'notes', label: 'Notes' },
    { key: 'history', label: 'History' },
  ]
  const target = (key: JumpKey) => (element: HTMLElement | null) => {
    targets.current[key] = element
  }

  const askDelete = () =>
    api.deletePreview(node.id).then(
      (preview) => setConfirmDelete(preview),
      (err: unknown) => setError(String(err)),
    )
  useRequest(asked, node.id, (action) => {
    if (action === 'delete') void askDelete()
    // The 3D view in its own floating window (D82), as its pop-out button does.
    else if (action === 'open-3d') setPoppedOut(true)
  })

  const moreItems: MenuItem[] = []
  if (!isSpecies && irc && (irc.is_ts || irc.count > 0) && onIrc) {
    moreItems.push({
      label: 'IRC…',
      icon: 'wave',
      detail: ircLine(irc),
      title: 'The IRC’s files, path and end points, in a window of their own',
      onSelect: onIrc,
    })
  }
  if (onRefine && node.atom_count > 0) {
    moreItems.push({
      label: 'Refine geometry…',
      icon: 'flask',
      title: 'Optimize the structure on this computer (D213)',
      onSelect: onRefine,
    })
  }
  if (onSinglePoint && node.atom_count > 0) {
    moreItems.push({
      label: 'Single point on this computer…',
      icon: 'flask',
      title: 'The energy of the structure as it is, with Psi4 on this computer (D240)',
      onSelect: onSinglePoint,
    })
  }
  if (onConformerSearch && node.atom_count > 0) {
    moreItems.push({
      label: 'Conformer search (CREST)…',
      icon: 'flask',
      title: 'A CREST conformer search of the structure, on this computer or in a Claude Code cloud session (D318)',
      onSelect: onConformerSearch,
    })
  }
  if (isSpecies && onMerge && node.atom_count > 0) {
    moreItems.push({
      label: 'Merge another species into this one…',
      icon: 'layers',
      title: 'The other free species dissolves into this one; its calculations move onto it (D262)',
      onSelect: onMerge,
    })
  }
  if (!isSpecies) {
    moreItems.push({
      label: 'Split into branches…',
      icon: 'branch',
      disabled: !branch,
      detail: branch ? undefined : 'Assign a branch first',
      title: 'Create child branches of this node’s branch (FR-BR-02)',
      onSelect: () => setSplitting(true),
    })
  }
  moreItems.push({
    label: isSpecies ? 'Delete species' : 'Delete node',
    icon: 'trash',
    danger: true,
    onSelect: () => void askDelete(),
  })

  return (
    <div
      ref={root}
      className={`inspector node-inspector${dragging ? ' dragging' : ''}`}
      aria-label="Node inspector"
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes('Files')) return
        event.preventDefault()
        event.stopPropagation()
        setDragging(true)
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => {
        event.preventDefault()
        event.stopPropagation()
        setDragging(false)
        const files = Array.from(event.dataTransfer.files)
        if (files.length) onDropFiles(files)
      }}
    >
      {/* D179: a sticky header that says what the node is, with its numbers first */}
      <header className="node-head" ref={head}>
        <div className="node-title">
          {node.role === 'transition_state' && !isSpecies && (
            <span className="ts-mark" title="Transition state">
              TS
            </span>
          )}
          <h2 title={name(node)}>{name(node)}</h2>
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
        <dl className={`node-stats${isSpecies ? ' species' : ''}`} aria-label="Energies">
          {!isSpecies && (
            <div title={relative?.title ?? 'No energies yet'}>
              <dt>
                {relative?.type ?? `Δ${energy.type}`}{' '}
                {isReference ? '(reference)' : referenceName ? `(rel. ${referenceName})` : '(no reference)'}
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
          )}
          <div
            title={
              frequencyWarning?.message ??
              (frequencyJob ? `From the frequency job at ${frequencyJob.composite_label}` : 'No frequency job on this node')
            }
          >
            <dt>Imaginary freq.</dt>
            <dd className={`stat-value small-value${frequencyWarning ? ' warn' : ''}`}>
              {frequencyJob?.result?.imaginary_count ?? <span className="stat-missing">—</span>}
              {frequencyWarning && (
                <>
                  {' '}
                  ⚠{' '}
                  <span className="stat-note">
                    {frequencyWarning.code === 'W-IMAG-MIN'
                      ? 'minimum expects 0'
                      : frequencyWarning.code === 'W-TS-NOFREQ'
                        ? 'no frequency job'
                        : 'TS expects 1'}
                  </span>
                </>
              )}
            </dd>
          </div>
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
        </dl>
        <nav className="jump-bar" aria-label="Sections">
          {jumps.map((j) => (
            <a
              key={j.key}
              href={`#node-${j.key}`}
              aria-current={active === j.key ? 'location' : undefined}
              onClick={(event) => {
                event.preventDefault()
                jump(j.key)
              }}
            >
              {j.label}
              {j.count !== undefined && <span className="count">{j.count}</span>}
            </a>
          ))}
        </nav>
      </header>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {shownWarnings.length > 0 && (
        <ul className="warnings" aria-label="Warnings">
          {shownWarnings.map((w, i) => (
            <li key={i}>
              <span className="badge warn">{w.code}</span> {w.message}
            </li>
          ))}
        </ul>
      )}

      <div className="jump-target" id="node-details" ref={target('details')} tabIndex={-1}>
        {(node.derived_from_id || children.length > 0 || group) && (
          <div className="facts">
            {node.derived_from_id && (
              <span>
                Derived from{' '}
                {parent ? (
                  <button className="link" onClick={() => onSelect(parent.id)}>
                    {name(parent)}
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
                      {name(child)}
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
        )}
        {/* D179: two columns: Status|Role, Step|Branch, Charge|Multiplicity */}
        <section className="fields two-column" aria-label="Details">
          <div className="wide">
            <TextField key={node.id} label="Label" value={node.label} onCommit={(label) => update({ label })} />
          </div>
          <label className={`field${isSpecies ? ' wide' : ''}`}>
            <span>Status</span>
            <select value={node.status} onChange={(event) => update({ status: event.target.value as Node['status'] })}>
              {STATUSES.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
          {!isSpecies && (
            <label className="field">
              <span>Role</span>
              <select value={node.role} onChange={(event) => update({ role: event.target.value as Node['role'] })}>
                {ROLES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!isSpecies && (
            <label className="field">
              <span>Step</span>
              <select value={node.step_id ?? ''} onChange={(event) => update({ step_id: event.target.value || null })}>
                <option value="">No step</option>
                {canvas.steps.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name || 'Unnamed step'}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!isSpecies && (
            <div className="field">
              <span>Branch</span>
              <span className="field-with-action">
                <select
                  aria-label="Branch"
                  value={node.branch_id ?? ''}
                  onChange={(event) => update({ branch_id: event.target.value || null })}
                >
                  <option value="">No branch</option>
                  {canvas.branches.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name || 'Unnamed branch'}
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
          )}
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
      </div>

      <div className="jump-target column" id="node-structure" ref={target('structure')} tabIndex={-1}>
        <PopOut popped={poppedOut} title={`3D view: ${name(node)}`} onDock={() => setPoppedOut(false)}>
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
                onStart={() => setVibrationPicker((n) => n + 1)}
                onUsed={(used, derived, structure) =>
                  onChanged(
                    used,
                    derived
                      ? `Structure ${structure} saved as a new node derived from “${name(node)}”.`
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
            onChanged(saved, derived ? `Saved as a new node derived from “${name(node)}”.` : undefined)
          }
        />
        <StericsSection node={node} nodes={nodes} />
      </div>

      <section aria-label="Calculations section" className="jump-target" id="node-calculations" ref={target('calculations')} tabIndex={-1}>
        <h3>Calculations</h3>
        {/* D131: a TS node's IRC, which never changes the node itself, is one line here (IRC… is in ⋯) */}
        {irc && !isSpecies && (irc.is_ts || irc.count > 0) && (
          <p className="irc-status small muted" aria-label="IRC">
            {ircLine(irc)}
          </p>
        )}
        <CalculationList
          nodeId={node.id}
          refreshKey={refreshKey}
          onChanged={onRefresh}
          onLoaded={setCalculations}
          minimum={node.role !== 'transition_state'}
          onFixMode={onFixMode}
        />
      </section>

      <NodeHandover nodeId={node.id} refreshKey={refreshKey} />

      <div className="jump-target column" id="node-transitions" ref={target('transitions')} tabIndex={-1}>
        {isSpecies ? (
          <section aria-label="Transitions">
            <div className="section-head">
              <h3>Joins or leaves on</h3>
              <button
                disabled={carriedBy.length > 0}
                title={
                  carriedBy.length ? 'Remove it from its transitions first' : 'Draw it on the canvas as an ordinary node (D69)'
                }
                onClick={() => setKind('node')}
              >
                Make it a node
              </button>
            </div>
            {carriedBy.length === 0 ? (
              <p className="muted">No transition yet. Select a transition to add this species as joining or leaving.</p>
            ) : (
              <ul className="plain transitions">
                {carriedBy.map((t) => {
                  const entry = t.species.find((s) => s.species_id === node.id)!
                  return (
                    <li key={t.id}>
                      <button className="link" onClick={() => onSelectTransition(t.id)}>
                        {endName(t.source_id)} → {endName(t.target_id)}
                      </button>
                      <span className={`chip species-${entry.direction}`}>{speciesChip(entry)}</span>
                    </li>
                  )
                })}
              </ul>
            )}
            <SpeciesConcentration node={node} settings={settings} onSave={update} />
          </section>
        ) : (
          <section aria-label="Transitions">
            <div className="section-head">
              <h3>Transitions</h3>
              {incoming.length + outgoing.length === 0 && !group && (
                <button
                  title="A substrate or fragment that joins or leaves on a transition; kept off the canvas (D69)"
                  onClick={() => setKind('species')}
                >
                  Make it a free species
                </button>
              )}
            </div>
            {incoming.length + outgoing.length === 0 ? (
              <p className="muted">None. Drag from a node’s right handle to another node on the canvas.</p>
            ) : (
              <ul className="plain transitions">
                {[...incoming, ...outgoing].map((t) => (
                  <li key={t.id}>
                    <button className="link" onClick={() => onSelectTransition(t.id)}>
                      {t.target_id === node.id ? `from ${endName(t.source_id)}` : `to ${endName(t.target_id)}`}
                    </button>
                    {t.direct && <span className="no-ts">no TS</span>}
                    <span className={`status status-${t.status}`}>{STATUSES.find((x) => x.value === t.status)?.label}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
        {!isSpecies && (node.path_edge_id || node.scan_path) && (
          <PathEdgeSection node={node} canvas={canvas} onChanged={onChanged} onSelectTransition={onSelectTransition} />
        )}
      </div>

      <div className="jump-target column" id="node-notes" ref={target('notes')} tabIndex={-1}>
        <Notes key={node.id} record={node.id} notes={node.notes} onSave={(notes) => update({ notes })} />
        {!isSpecies && (
          <PinnedNotesSection
            notes={pinnedNotes}
            onAdd={() => onEditNote(null)}
            onEdit={onEditNote}
          />
        )}
      </div>

      <section aria-label="Node history" className="jump-target" id="node-history" ref={target('history')} tabIndex={-1}>
        <h3>History of this node</h3>
        <HistoryList
          entries={history}
          names={recordNames(canvas)}
          onRestore={restore}
          onUndo={setUndoing}
          older={{ asked: historyAsked, ask: setHistoryAsked }}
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
            if (result.files.some((f) => f.deleted.some((d) => d.id === node.id))) onDeleted()
            else onChanged(node, `Undid the import of ${result.files.map((f) => f.file).join(', ')}.`)
          }}
        />
      )}

      {confirmDelete && (
        <ConfirmDialog
          title={isSpecies ? 'Delete species?' : 'Delete node?'}
          action={() => api.deleteNode(node.id)}
          onDone={() => {
            setConfirmDelete(null)
            onDeleted()
          }}
          onClose={() => setConfirmDelete(null)}
        >
          <p>This deletes:</p>
          <ul>
            <li>
              the {isSpecies ? 'free species' : 'node'} “{name(node)}”
            </li>
            <li>
              {confirmDelete.calculations} calculation{confirmDelete.calculations === 1 ? '' : 's'}{' '}
              on it
            </li>
            <li>
              {confirmDelete.transitions.length} transition{confirmDelete.transitions.length === 1 ? '' : 's'}
              {confirmDelete.transitions.length > 0 && ':'}
              {confirmDelete.transitions.length > 0 && (
                <ul aria-label="Transitions deleted with the node">
                  {confirmDelete.transitions.map((t) => (
                    <li key={t.id}>
                      {endName(t.source_id)} → {endName(t.target_id)}
                    </li>
                  ))}
                </ul>
              )}
            </li>
            {node.notes.trim() && <li>the text in its Notes field</li>}
            {pinnedNotes.length > 0 && (
              <li>
                {pinnedNotes.length} note{pinnedNotes.length === 1 ? '' : 's'} pinned to its card
              </li>
            )}
          </ul>
          {confirmDelete.species_on.length > 0 && (
            <>
              <p>It is taken off these transitions, which stay:</p>
              <ul aria-label="Transitions the species is taken off">
                {confirmDelete.species_on.map((t) => (
                  <li key={t.id}>
                    {endName(t.source_id)} → {endName(t.target_id)}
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
      )}
      {splitting && branch && (
        <SplitDialog
          node={node}
          branch={branch}
          onClose={() => setSplitting(false)}
          onDone={(created) => {
            setSplitting(false)
            onChanged(node, `Created ${created.map((b) => b.name || 'a branch').join(' and ')}.`)
          }}
        />
      )}
    </div>
  )
}
