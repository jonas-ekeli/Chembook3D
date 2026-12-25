import type { GeometryRows, HistoryEntry } from '../api'
import { reportedChange } from '../reported'
import type { ReportedValue } from '../api'
import { CALCULATION_TYPES, HISTORY_MOST, HISTORY_PAGE, NOTE_CORNER_LABEL, ROLES, speciesChip, STATUSES, type NoteCorner } from '../api'
import { noteTitle } from '../notes'
import { hartree, ranges } from '../util'

const FIELD_LABELS: Record<string, string> = {
  label: 'Label',
  role: 'Role',
  charge: 'Charge',
  multiplicity: 'Multiplicity',
  status: 'Status',
  tags: 'Tags',
  notes: 'Notes',
  geometry: 'Coordinates',
  step_id: 'Step',
  branch_id: 'Branch',
  group_id: 'Group',
  path_edge_id: 'Scan path shown on edge',
  canvas_id: 'Canvas',
}

/** Names of steps, branches, groups and nodes, to show ids in history entries readably. */
export type Names = Map<string, string>

function named(names: Names, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value)) return value.length ? value.map((v) => named(names, v)).join(', ') : '—'
  return names.get(String(value)) || 'a deleted record'
}

// oxlint-disable-next-line complexity
function show(field: string | null, value: unknown, names: Names = new Map()): string {
  // D193: the canvas a record is on; none is the main canvas.
  if ((field === 'canvas_id' || field === 'parent_id') && (value === null || value === undefined)) return 'Main canvas'
  if (value === null || value === undefined || value === '') return '—'
  if (field === 'status') return STATUSES.find((s) => s.value === value)?.label ?? String(value)
  if (field === 'role') return ROLES.find((r) => r.value === value)?.label ?? String(value)
  if (field === 'tags') return (value as string[]).length ? (value as string[]).join(', ') : '—'
  if (field === 'geometry') return `${(value as GeometryRows).length} atoms`
  if (field === 'kind') return value === 'species' ? 'free species' : 'node'
  if (field === 'species') {
    // D69: the free species on a transition
    const entries = value as { species_id: string; direction: 'joins' | 'leaves'; count: number }[]
    if (!entries.length) return 'none'
    return entries
      .map((e) => speciesChip({ ...e, label: names.get(e.species_id) || 'a deleted species' }))
      .join(', ')
  }
  if (field && ID_FIELDS.has(field)) return named(names, value)
  if (field === 'outcomes') {
    // D83: a selectivity's outcomes, by name
    const outcomes = value as { name: string }[]
    return outcomes.length ? outcomes.map((o) => o.name).join(', ') : 'none'
  }
  if (field === 'member_ids') {
    // D89: a group's members, in order
    const ids = value as string[]
    return ids.length ? ids.map((id) => named(names, id)).join(', ') : 'none'
  }
  if (field === 'path') {
    // D86: a turnover's pathway, in order
    const ids = value as string[]
    return ids.length ? ids.map((id) => named(names, id)).join(' → ') : 'none'
  }
  if (field === 'compare_id') return 'another turnover'
  if (field === 'members') {
    // D171: a conformer equilibrium's members, with their counts
    const members = value as { id: string; count: number }[]
    return members.length
      ? members.map((m) => named(names, m.id) + (m.count > 1 ? ` ×${m.count}` : '')).join(', ')
      : 'none'
  }
  if (field === 'conformers') return value === 'lowest' ? 'lowest TS only' : 'Boltzmann sum'
  if (field === 'temperature') return `${String(value)} K`
  if (field === 'notes') {
    const text = String(value)
    return text.length > 60 ? `“${text.slice(0, 60)}…”` : `“${text}”`
  }
  return String(value)
}

const ID_FIELDS = new Set([
  'canvas_id',
  'parent_id',
  'face_id',
  'step_id',
  'branch_id',
  'group_id',
  'representative_id',
  'outgoing_branch_id',
  'parent_ids',
  'incoming_branch_ids',
  'reference_id',
  'path_edge_id',
  'start_id',
  'next_ids',
])

const STRUCTURE_FIELDS: Record<string, string> = {
  canvas_id: 'Canvas',
  parent_id: 'Inside',
  face_id: 'Face',
  name: 'Name',
  label: 'Label',
  notes: 'Notes',
  status: 'Status',
  colour: 'Colour',
  position: 'Position',
  parent_ids: 'Parents',
  step_id: 'Step',
  representative_id: 'Representative',
  member_ids: 'Member order',
  outgoing_branch_id: 'Outgoing branch',
  incoming_branch_ids: 'Incoming branches',
  species: 'Free species',
  level: 'Level of theory',
  energy_type: 'Energy',
  temperature: 'Temperature',
  conformers: 'Conformers',
  excess: 'Shown for two outcomes',
  outcomes: 'Outcomes',
  path: 'Pathway',
  compare_id: 'Compared with',
  reference_id: 'Free species balanced from',
  members: 'Conformers and TSs',
  start_id: 'Start from',
  next_ids: 'Next step TSs',
}

const STRUCTURE_TYPES: Record<string, string> = {
  step: 'step',
  branch: 'branch',
  transition: 'transition',
  group: 'group',
  selectivity: 'selectivity',
  turnover: 'turnover',
  equilibrium: 'conformer equilibrium',
  sub_investigation: 'sub-investigation',
}

// oxlint-disable-next-line complexity
function describeStructure(entry: HistoryEntry, names: Names): string | null {
  const kind = STRUCTURE_TYPES[entry.record_type]
  if (!kind) return null
  const value = (entry.new_value ?? entry.old_value) as Record<string, unknown> | null
  const title = String(value?.name ?? value?.label ?? '')
  if (entry.record_type === 'transition' && value && entry.action !== 'update') {
    const ends = `${named(names, value.source_id)} → ${named(names, value.target_id)}`
    return entry.action === 'create' ? `Transition added: ${ends}` : `Transition deleted: ${ends}`
  }
  if (entry.action === 'reconnect' && value) {
    const members = (value.member_ids as string[]) ?? []
    return `Grouped ${members.length} nodes as “${title || 'Group'}” (${named(names, members)})`
  }
  if (entry.action === 'add_members' && value) {
    const before = new Set(((entry.old_value as Record<string, unknown> | null)?.member_ids as string[]) ?? [])
    const added = ((value.member_ids as string[]) ?? []).filter((id) => !before.has(id))
    return `Added ${added.length} node${added.length === 1 ? '' : 's'} to group “${title || 'Group'}” (${named(names, added)})`
  }
  if (entry.action === 'remove_member' && value) {
    const after = new Set((value.member_ids as string[]) ?? [])
    const before = ((entry.old_value as Record<string, unknown> | null)?.member_ids as string[]) ?? []
    const removed = before.filter((id) => !after.has(id))
    return `Took ${named(names, removed)} out of group “${title || 'Group'}”`
  }
  if (entry.action === 'dissolve') return `Dissolved ${kind} “${title || (kind === 'group' ? 'Group' : 'Sub-investigation')}”`
  if (entry.action === 'create') return `Created ${kind}${title ? ` “${title}”` : ''}`
  if (entry.action === 'delete') return `Deleted ${kind}${title ? ` “${title}”` : ''}`
  const field = entry.field ?? ''
  const label = STRUCTURE_FIELDS[field] ?? field
  if (field === 'notes' || field === 'level') return `${label} of the ${kind} changed`
  if (field === 'outcomes' && show(field, entry.old_value) === show(field, entry.new_value)) {
    return `Outcomes ${show(field, entry.new_value)}: transition states or experiment changed`
  }
  if (field === 'temperature' && entry.new_value === null) return 'Temperature: back to the G_qh setting'
  if (field === 'temperature' && entry.old_value === null) return `Temperature: G_qh setting → ${show(field, entry.new_value)}`
  return `${label}: ${show(field, entry.old_value, names)} → ${show(field, entry.new_value, names)}`
}

const CALCULATION_FIELDS: Record<string, string> = {
  level: 'Level of theory',
  geometry_level: 'Geometry level',
  notes: 'Calculation notes',
  geometry: 'Calculation coordinates',
  energy: 'Energy',
}

const energy = (value: unknown) => (typeof value === 'number' ? hartree(value) : show(null, value))

/** D259: calculations removed from a node, with those sitting on them. */
function describeRemoval(entry: HistoryEntry): string | null {
  if (entry.action !== 'remove_calculations') return null
  const value = entry.old_value as {
    calculation?: { type: string; level: string | null }
    linked?: unknown[]
    files?: string[]
  } | null
  const one = value?.calculation
  const type = one ? (CALCULATION_TYPES[one.type] ?? one.type) : 'calculation'
  let text = `Removed the ${type.startsWith('TS') ? type : type.toLowerCase()}${one?.level ? ` at ${one.level}` : ''}`
  const linked = value?.linked?.length ?? 0
  if (linked) text += ` with ${linked} calculation${linked === 1 ? '' : 's'} sitting on it`
  if (value?.files?.length) text += `; the copy of ${value.files.join(', ')} removed`
  return text
}

// oxlint-disable-next-line complexity
function describeOther(entry: HistoryEntry): string | null {
  const value = entry.new_value as Record<string, unknown> | null
  if (entry.record_type === 'calculation') {
    if (entry.action === 'create' && value) {
      const type = CALCULATION_TYPES[String(value.type)] ?? String(value.type)
      return `Imported ${type.startsWith('TS') ? type : type.toLowerCase()} at ${String(value.level)} from ${String(value.file)} (step ${String(value.step)})`
    }
    const field = CALCULATION_FIELDS[entry.field ?? ''] ?? entry.field
    if (entry.field === 'notes') return `${field} changed`
    // D112: "Use this structure" on a scan path node changes the scan's own geometry and energy.
    if (entry.field === 'geometry') return `${field} changed (${show('geometry', entry.old_value)} → ${show('geometry', entry.new_value)})`
    if (entry.field === 'energy') return `${field}: ${energy(entry.old_value)} → ${energy(entry.new_value)}`
    // D117: points taken out of a scan path or put back, as runs, never the raw list.
    if (entry.field === 'removed_points') return describeTrim(entry.old_value, entry.new_value)
    return `${field}: ${show(null, entry.old_value)} → ${show(null, entry.new_value)}`
  }
  if (entry.record_type === 'source_file') {
    const names: Record<string, string> = {
      original_name: 'File name',
      origin_device: 'Origin device',
      origin_path: 'Origin path',
    }
    return `${names[entry.field ?? ''] ?? entry.field}: ${show(null, entry.old_value)} → ${show(null, entry.new_value)}`
  }
  if (entry.record_type === 'batch_import' && value) {
    // D97: one entry for a whole folder; each file's own records follow it.
    const files = (value.files as { file: string }[] | undefined) ?? []
    return `Imported ${files.length} file${files.length === 1 ? '' : 's'} from ${String(value.folder)}: ${files.map((f) => f.file).join(', ')}`
  }
  if (entry.record_type === 'custom_basis' || entry.record_type === 'custom_dispersion') {
    const what = entry.record_type === 'custom_basis' ? 'custom basis set' : 'custom dispersion'
    if (entry.action === 'create' && value) return `Named a ${what} “${String(value.name)}”`
    return `Added elements to a ${what}: ${show(null, entry.new_value)}`
  }
  return null
}

function describeTrim(before: unknown, after: unknown): string {
  const old = new Set(Array.isArray(before) ? (before as number[]) : [])
  const now = Array.isArray(after) ? (after as number[]) : []
  const removed = now.filter((p) => !old.has(p))
  const restored = [...old].filter((p) => !now.includes(p))
  const points = (list: number[]) => `point${list.length === 1 ? '' : 's'} ${ranges(list)}`
  const parts = []
  if (removed.length) parts.push(`Removed ${points(removed)} from the scan path`)
  if (restored.length) parts.push(`${removed.length ? 'put' : 'Put'} ${points(restored)} back in the scan path`)
  const total = now.length ? `${now.length} removed in all` : 'none removed now'
  return `${parts.join(', ') || 'Scan path points unchanged'} (${total})`
}

/** D85, A35: a pinned note's changes, recorded on its node. */
function describeNote(entry: HistoryEntry): string | null {
  if (entry.record_type !== 'note') return null
  const value = (entry.new_value ?? entry.old_value) as { title?: string; body?: string } | null
  const name = `“${noteTitle({ title: value?.title ?? '', body: value?.body ?? '' })}”`
  if (entry.action === 'create') return `Pinned a note ${name}`
  if (entry.action === 'delete') return `Deleted the pinned note ${name}`
  const field = entry.field ?? ''
  const before = (entry.old_value as Record<string, unknown> | null)?.[field]
  const after = (entry.new_value as Record<string, unknown> | null)?.[field]
  const title = (entry.new_value as { title?: string } | null)?.title
  const named = title ? ` “${title}”` : ''
  if (field === 'body') return `Text of the pinned note${named} changed`
  if (field === 'title') return `Pinned note title: “${String(before ?? '')}” → “${String(after ?? '')}”`
  if (field === 'corner') {
    const corner = (c: unknown) => NOTE_CORNER_LABEL[c as NoteCorner]?.toLowerCase() ?? String(c)
    return `Pinned note${named} moved: ${corner(before)} → ${corner(after)}`
  }
  return `Pinned note${named} ${field}: ${String(before)} → ${String(after)}`
}

const THERMO_FIELDS: Record<string, string> = {
  qh_temperature: 'G_qh temperature',
  qh_cutoff: 'G_qh cutoff',
  standard_state: 'Standard state of G and G_qh',
}
/** D252: kept in the same record as the thermochemistry. */
const TOLERANCE_LABEL = 'Same geometry tolerance'

function thermoValue(field: string, value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (field === 'qh_temperature') return `${String(value)} K`
  if (field === 'qh_cutoff') return `${String(value)} cm⁻¹`
  if (field === 'geometry_tolerance') return `${String(value)} Å`
  return String(value)
}

/** D159: the investigation's own G_qh temperature, cutoff and standard state. */
function describeThermo(entry: HistoryEntry): string | null {
  if (entry.record_type !== 'thermochemistry') return null
  if (entry.action === 'create') {
    const value = (entry.new_value ?? {}) as Record<string, unknown>
    // D252: an investigation with its thermochemistry already takes only the tolerance.
    const thermo = Object.keys(THERMO_FIELDS).filter((f) => f in value)
    const all = thermo.map((f) => `${THERMO_FIELDS[f]} ${thermoValue(f, value[f])}`)
    if ('geometry_tolerance' in value) all.push(`${TOLERANCE_LABEL} ${thermoValue('geometry_tolerance', value.geometry_tolerance)}`)
    const what = thermo.length ? 'Thermochemistry' : TOLERANCE_LABEL
    return `${what} kept in the investigation, from the app's settings: ${all.join(', ')}`
  }
  const field = entry.field ?? ''
  const label = field === 'geometry_tolerance' ? TOLERANCE_LABEL : THERMO_FIELDS[field]
  return `${label ?? field}: ${thermoValue(field, entry.old_value)} → ${thermoValue(field, entry.new_value)}`
}

/** D327: levels of theory an earlier version read wrongly, corrected when it was opened. */
function describeLevels(entry: HistoryEntry): string | null {
  return entry.record_type === 'levels' ? `Levels of theory read again: ${String(entry.new_value)}` : null
}

/** D235h, D235j, D236: a playground merged into this investigation, that merge undone, and this
 * investigation made from a playground. */
function describeMerge(entry: HistoryEntry): string | null {
  if (entry.record_type !== 'playground') return null
  const value = (entry.new_value ?? {}) as { name?: string; counts?: Record<string, number> }
  const name = `“${value.name ?? 'a playground'}”`
  const counts = value.counts ?? {}
  if (entry.action === 'merge') {
    return `Merged from playground ${name}: ${counts.added ?? 0} added, ${counts.changed ?? 0} changed, ${counts.removed ?? 0} removed`
  }
  if (entry.action === 'undo_merge') {
    const parts = [`${counts.removed ?? 0} removed`, `${counts.restored ?? 0} brought back`, `${counts.put_back ?? 0} put back`]
    if (counts.kept) parts.push(`${counts.kept} kept as changed later`)
    return `Undid the merge from playground ${name}: ${parts.join(', ')}`
  }
  if (entry.action === 'detach') {
    // D236: this investigation was that playground until it was moved out
    const original = (entry.new_value as { original_name?: string } | null)?.original_name
    return `Made its own investigation from playground ${name}${original ? ` of “${original}”` : ''}`
  }
  return null
}

/** D262: two nodes merged, and that merge undone. */
function describeNodeMerge(entry: HistoryEntry): string | null {
  if (entry.action !== 'merge_nodes' && entry.action !== 'undo_merge_nodes') return null
  const value = (entry.new_value ?? {}) as { from_label?: string; into_label?: string }
  const pair = `“${value.from_label || 'Untitled'}” into “${value.into_label || 'Untitled'}”`
  return entry.action === 'merge_nodes' ? `Merged ${pair}` : `Undid the merge of ${pair}`
}

/** D315c: an archive report applied (outputs' origins now in the archive), and that undone. */
function describeArchive(entry: HistoryEntry): string | null {
  if (entry.record_type !== 'archive') return null
  const files = ((entry.action === 'archive' ? entry.new_value : entry.old_value) as { files?: unknown[] } | null)?.files
  const count = files?.length ?? 0
  const outputs = `${count} output${count === 1 ? '' : 's'}`
  return entry.action === 'archive'
    ? `Archive report applied: the origin of ${outputs} is now the archive`
    : `Undid an archive report: the origin of ${outputs} is back to where it was`
}

/** D102: an import undone, one file or a whole batch. */
// oxlint-disable-next-line complexity
function describeUndo(entry: HistoryEntry): string | null {
  if (entry.action === 'undo_import') {
    const value = entry.old_value as {
      file?: string
      calculations?: unknown[]
      deleted?: unknown[]
      group?: { label: string } | null
    } | null
    const count = value?.calculations?.length ?? 0
    const deleted = value?.deleted?.length ?? 0
    let text = `Undid the import of ${String(value?.file ?? 'a file')}: ${count} calculation${count === 1 ? '' : 's'} removed`
    if (value?.group) text += `, group “${value.group.label || 'Group'}” deleted`
    else if (deleted) text += `, ${deleted} node${deleted === 1 ? '' : 's'} it made deleted`
    return text
  }
  if (entry.record_type === 'batch_import' && entry.action === 'undo') {
    const value = entry.old_value as { folder?: string; files?: string[] } | null
    const files = value?.files ?? []
    return `Undid the batch import from ${String(value?.folder ?? 'a folder')}: ${files.join(', ')}`
  }
  return null
}

/** D336: the second parent or TS child of a Saga node request gave the node its geometry. */
function describeSagaReplacement(entry: HistoryEntry): string | null {
  if (entry.action !== 'saga_geometry_replaced') return null
  const value = entry.new_value as { attempt?: string; by?: string; kind?: string } | null
  const job = value?.kind === 'child' ? 'TS child' : 'parent'
  const short = (attempt?: string) => (attempt ?? '').slice(0, 8)
  return `Saga ${job} ${short(value?.by)} replaced the geometry of the earlier ${job} ${short(value?.attempt)}, whose calculations are kept`
}

// oxlint-disable-next-line complexity
function describe(entry: HistoryEntry, names: Names): string {
  const other =
    describeMerge(entry) ??
    describeNodeMerge(entry) ??
    describeArchive(entry) ??
    describeUndo(entry) ??
    describeSagaReplacement(entry) ??
    describeRemoval(entry) ??
    describeNote(entry) ??
    describeThermo(entry) ??
    describeLevels(entry) ??
    describeOther(entry) ??
    describeStructure(entry, names)
  if (other !== null) return other
  if (entry.action === 'split') return `Split into branches ${named(names, entry.new_value)}`
  if (entry.action === 'create') {
    const snapshot = entry.new_value as { label?: string; derived_from_id?: string | null } | null
    const what = snapshot?.derived_from_id ? 'Created as a derived node' : 'Created'
    return snapshot?.label ? `${what}: “${snapshot.label}”` : what
  }
  if (entry.action === 'delete') {
    const snapshot = entry.old_value as { label?: string } | null
    return snapshot?.label ? `Deleted “${snapshot.label}”` : 'Deleted'
  }
  const field = entry.field ?? ''
  if (field === 'reported') return reportedChange(entry.old_value as ReportedValue[], entry.new_value as ReportedValue[])
  if (field === 'geometry') {
    if (entry.old_value == null) return `Coordinates added (${show(field, entry.new_value)})`
    if (entry.new_value == null) return `Coordinates removed (${show(field, entry.old_value)})`
    return `Coordinates changed (${show(field, entry.old_value)} → ${show(field, entry.new_value)})`
  }
  return `${FIELD_LABELS[field] ?? field}: ${show(field, entry.old_value, names)} → ${show(field, entry.new_value, names)}`
}

function canRestore(entry: HistoryEntry): boolean {
  if (entry.record_type !== 'node') return false
  if (entry.action !== 'update' || !entry.field || !(entry.field in FIELD_LABELS)) return false
  // D90: restoring to no coordinates removes them (refused on a node with calculations).
  return entry.field !== 'geometry' || Array.isArray(entry.old_value) || entry.old_value == null
}

/** The node an entry belongs to: the record itself, or the node a calculation was added to. */
function RecordLink({
  entry,
  labels,
  names,
  onSelect,
}: {
  entry: HistoryEntry
  labels: Map<string, string>
  names: Names
  onSelect?: (recordId: string) => void
}) {
  const value = entry.new_value as { node_id?: string } | null
  // A pinned note's changes are recorded on its node (D85).
  const nodeId =
    entry.record_type === 'node' || entry.record_type === 'note' ? entry.record_id : (value?.node_id ?? null)
  if (['thermochemistry', 'playground', 'levels'].includes(entry.record_type)) {
    return <span className="muted">investigation</span>
  }
  if (STRUCTURE_TYPES[entry.record_type]) {
    const name = names.get(entry.record_id)
    return <span className="muted">{name ? `${STRUCTURE_TYPES[entry.record_type]} ${name}` : STRUCTURE_TYPES[entry.record_type]}</span>
  }
  if (nodeId && labels.has(nodeId) && onSelect) {
    return (
      <button className="link" onClick={() => onSelect(nodeId)}>
        {labels.get(nodeId) || 'Untitled node'}
      </button>
    )
  }
  if (entry.record_type !== 'node' && !nodeId) return <span className="muted">—</span>
  return <span className="muted">{(nodeId && labels.get(nodeId)) ?? 'deleted node'}</span>
}

/** Append-only change history (FR-HIST-01…03). Restoring an old value makes a new change;
 * entries themselves are never edited (P15). */
export function HistoryList({
  entries,
  labels,
  names: known,
  onRestore,
  onSelect,
  onUndo,
  older,
}: {
  entries: HistoryEntry[]
  labels?: Map<string, string>
  names?: Names
  onRestore?: (entry: HistoryEntry) => void
  onSelect?: (recordId: string) => void
  /** D102: undo the import an entry records (one file, or a whole batch) */
  onUndo?: (entry: HistoryEntry) => void
  /** D330: how many entries were asked for, and how to ask for more. */
  older?: { asked: number; ask: (count: number) => void }
}) {
  const names = known ?? labels ?? new Map<string, string>()
  if (entries.length === 0) return <p className="muted">No changes recorded yet.</p>
  const list = (
    <ol className="history" aria-label="History">
      {entries.map((entry) => (
        <li key={entry.id}>
          <time dateTime={entry.timestamp} title={entry.timestamp}>
            {new Date(entry.timestamp).toLocaleString()}
          </time>
          {labels && (
            <span className="record">
              <RecordLink entry={entry} labels={labels} names={names} onSelect={onSelect} />
            </span>
          )}
          <span className="what">{describe(entry, names)}</span>
          {entry.source !== 'manual' && <span className="badge">{entry.source}</span>}
          {onRestore && canRestore(entry) && (
            <button className="small" onClick={() => onRestore(entry)}>
              Restore old value
            </button>
          )}
          {onUndo && entry.undo && (
            <button className="small" onClick={() => onUndo(entry)}>
              {entry.undo === 'batch'
                ? 'Undo batch'
                : entry.undo === 'merge' || entry.undo === 'node_merge'
                  ? 'Undo merge'
                  : entry.undo === 'archive'
                    ? 'Undo archive'
                    : 'Undo import'}
            </button>
          )}
        </li>
      ))}
    </ol>
  )
  return (
    <>
      {list}
      {older && entries.length >= HISTORY_MOST ? (
        <p className="muted small">Only the newest {HISTORY_MOST} changes are listed.</p>
      ) : (
        older &&
        entries.length >= older.asked && (
          <button className="small" onClick={() => older.ask(older.asked + HISTORY_PAGE)}>
            Show older
          </button>
        )
      )}
    </>
  )
}
