// Thin client for the local backend API (src/chembook3d/api/routes.py). All rules live in
// the backend; the UI only shows what it returns.

import type { HydrogenMode, Rotation } from './chem'
import type { StericColours } from './display'
import type { ThemeChoice } from './theme'

export type Status = 'planned' | 'running_externally' | 'done' | 'failed' | 'rejected' | 'superseded'
export type Role = 'minimum' | 'transition_state' | 'unspecified'

export const STATUSES: { value: Status; label: string }[] = [
  { value: 'planned', label: 'Planned' },
  { value: 'running_externally', label: 'Running externally' },
  { value: 'done', label: 'Done' },
  { value: 'failed', label: 'Failed' },
  { value: 'rejected', label: 'Rejected' },
  { value: 'superseded', label: 'Superseded' },
]

export const ROLES: { value: Role; label: string }[] = [
  { value: 'unspecified', label: 'Unspecified' },
  { value: 'minimum', label: 'Minimum' },
  { value: 'transition_state', label: 'Transition state' },
]

export type SyncState =
  | 'not_linked'
  | 'no_git'
  | 'up_to_date'
  | 'not_pushed'
  | 'behind'
  | 'diverged'
  | 'unreachable'
  | 'error'

/** Git sync state of an investigation (D71). */
export type SyncStatus = {
  state: SyncState
  message: string
  remote: string | null
  local: { when: string; summary: string } | null
  upstream: { when: string; summary: string } | null
  /** FR-SYNC-10 (D247): a synced file, the database above all, near or over GitHub's 100 MB. */
  size_warning?: string | null
}

export type SyncConflict = SyncStatus & { folder: string }

/** What a sync answered, as the app's notice or error line says it, with the FR-SYNC-10 size
 * warning (D247) after it when a synced file nears or passes GitHub's 100 MB limit. */
export function syncMessage(status: SyncStatus): string {
  return `Sync: ${status.message}${status.size_warning ? `. ${status.size_warning}` : ''}`
}

/** States in which a sync did not get through; the app says why. */
export const SYNC_PROBLEMS: SyncState[] = ['no_git', 'unreachable', 'error']

/** GitHub refuses files over 100 MB (FR-SYNC-09). */
export const LARGE_FILE = 100 * 1024 * 1024

export type Investigation = {
  name: string
  folder: string
  /** Linked to a Git repository (D71). */
  linked: boolean
  /** What the pull on open found, when linked. */
  sync: SyncStatus | null
  /** D235: set when this investigation is a playground, a working copy of another. */
  playground?: PlaygroundInfo | null
  /** D235h: a merged playground opens read-only. */
  read_only?: boolean
}

/** D235: what the playground band shows. */
export type PlaygroundInfo = {
  name: string
  original_folder: string
  original_name: string
  /** The original's folder still holds the investigation the playground was made from. */
  original_found: boolean
  created_at: string | null
  merged_at: string | null
}

/** D235: a playground the start page lists under its original. */
export type PlaygroundRow = {
  folder: string
  name: string
  created_at: string | null
  merged_at: string | null
  /** The original's history entries since the playground was made (null: not readable). */
  changed: number | null
  /** Made from another investigation (a folder copied in by hand). */
  foreign: boolean
}

/** D235h: one field of a change in a merge review, as the base, the playground and the original have it. */
export type MergeField = {
  field: string
  base: unknown
  playground: unknown
  original: unknown
  /** Changed on both sides to different values. */
  conflict: boolean
}

/** D235h: one tick box of the merge review: a record the playground added, changed or removed. */
export type MergeChange = {
  id: string
  record_type: string
  record_id: string
  kind: 'added' | 'changed' | 'removed' | 'conflict'
  label: string
  summary: string
  fields: MergeField[]
  /** Why it is a conflict; ticking it takes the playground's version. */
  conflict: string | null
  /** Ticked when the review opens. */
  ticked: boolean
  /** The changes it needs, brought with it. */
  requires: string[]
  /** Why it cannot be merged (a removal the original has added to since). */
  blocked: string | null
}

export type MergeReview = {
  playground: { name: string; folder: string; created_at: string | null }
  original_name: string
  /** The original's history entries since the playground was made. */
  changed_since: number
  sections: { key: string; title: string; changes: MergeChange[] }[]
  /** D264b: what to look at first, never a blocker (proposed edges still open). */
  warnings?: string[]
  /** D311: every Saga job of the playground, oldest first. */
  saga_jobs?: PlaygroundSagaJob[]
}

/** D311: one Saga attempt of a playground, as the merge review lists it. */
export type PlaygroundSagaJob = {
  attempt: string
  name: string
  node_id: string
  node_label: string | null
  /** prepared | submitted | queued | running | ended | imported */
  state: string
  /** submitted, queued or running */
  unfinished: boolean
  /** null: its node is in the original already; else the review change that adds (or, with moves_unless_ticked, removes) the node. */
  change_id: string | null
  moves_unless_ticked?: boolean
}

/** D311: the Saga jobs a merge moves to the original and those that stay with the playground. */
export type MergeSaga = {
  carried: PlaygroundSagaJob[]
  left: PlaygroundSagaJob[]
  notice: string | null
}

export type MergeResult = {
  counts: { added: number; changed: number; removed: number }
  /** Changes brought because a ticked one needs them. */
  brought: string[]
  blockers: string[]
  /** The original's backup, in its backups folder (after a merge). */
  backup: string | null
  history_id: number | null
  saga_jobs?: MergeSaga | null
}

/** D235g: what Discard's confirmation names. */
export type PlaygroundDiscardPreview = {
  folder: string
  name: string
  original_name: string
  files: number
  /** Bytes in its folder. */
  size: number
  /** Bytes discarding frees: files hard-linked with the original's free nothing. */
  frees: number
  /** D311d: its Saga jobs still submitted, queued or running; Discard waits for them. */
  saga_running?: PlaygroundSagaJob[]
  /** Why Discard is refused now, naming those jobs. */
  refused?: string | null
}

/** D236: what Make its own investigation… starts from. */
export type PlaygroundDetachPreview = {
  folder: string
  /** The playground's name. */
  name: string
  original_name: string
  /** The default name: "Original (Playground)". */
  new_name: string
  /** The default place: the folder the original is in. */
  place: string
  merged: boolean
  /** D311c: the Saga jobs that move with it. */
  saga_jobs?: number
}

export type CalculationType =
  | 'optimization'
  | 'ts_optimization'
  | 'frequency'
  | 'single_point'
  | 'conformer_search'
  | 'other'

export const CALCULATION_TYPES: Record<string, string> = {
  optimization: 'Optimization',
  ts_optimization: 'TS optimization',
  frequency: 'Frequency',
  single_point: 'Single point',
  conformer_search: 'Conformer search',
  other: 'Other',
}

/** An automatic, non-blocking finding (docs/spec/02 §4); never changes a status. */
export type Finding = { code: string; message: string; calculation_id?: string | null }

/** D69: a pathway node, or a free species (substrate or fragment) kept off the canvas. */
export type NodeKind = 'node' | 'species'

export type Node = {
  id: string
  label: string
  kind: NodeKind
  role: Role
  charge: number | null
  multiplicity: number | null
  status: Status
  tags: string[]
  notes: string
  formula: string | null
  atom_count: number
  xyz: string | null
  derived_from_id: string | null
  calculation_count: number
  warnings: Finding[]
  step_id: string | null
  branch_id: string | null
  group_id: string | null
  origin_branch_id: string | null
  /** D193: the sub-investigation whose canvas the node is drawn on; null (or absent in an older
   * read-only copy) is the main canvas. Its position is on that canvas. */
  canvas_id?: string | null
  pos_x: number
  pos_y: number
  /** The orientation saved from the 3D view, used by the structure-mode card. */
  view_rotation: Rotation | null
  /** D112: it has a scan path (an xTB path.xyz or xtbscan.log, a joined scan, or D200 a Gaussian
   * or ORCA scan), so it can be shown on an edge. */
  scan_path: boolean
  /** D121: the edge a scan path node is shown on, as a chip there. */
  path_edge_id: string | null
  /** D121: set to show only the chip; layout, no history. */
  on_edge_only: boolean
  /** D121: its box is off the canvas now (set so, linked, still only a scan path, no edges or
   * group of its own). */
  on_edge: boolean
  /** D160: a free species' own concentration; null follows the investigation's standard state. */
  concentration?: Concentration | null
  /** D343c: what papers report for this node, never an energy of the app; absent in an older
   * read-only copy. */
  reported?: ReportedValue[]
  created_at: string
  updated_at: string
}

/** D160: what a free species' G and G_qh are taken at, on top of the 1 M standard state. */
/** D343d: how far the app could check a reported number. */
export type ReportedCheck = 'text' | 'not_in_text' | 'picture' | 'not_read' | 'unchecked' | 'user'

/** D343c: one value a paper reports for a node; entries of one `set_id` were recorded
 * together. `value` is in kcal/mol, null when not read. */
export type ReportedValue = {
  id: string
  set_id: string
  citation: string
  doi: string | null
  quantity: string
  energy_type: EnergyType | null
  level: string
  conditions: string
  zero: string
  file: string | null
  is_zero: boolean
  name: string
  printed: string | null
  unit: string
  value: number | null
  page: number | null
  place: string
  check: ReportedCheck
  note: string
}

export type ReportedSet = {
  set_id: string
  citation: string
  quantity: string
  level: string
  entries: (Pick<ReportedValue, 'id' | 'name' | 'printed'> & { node_id: string })[]
}

export type ReportedComparison = {
  set_id: string
  citation: string
  quantity: string
  paper_type: string | null
  paper_level: string
  paper_conditions: string
  paper_zero: string
  own_level: { key: string; label: string } | null
  own_type: EnergyType
  zero_node: { id: string; label: string } | null
  unit: string
  rows: {
    name: string
    node_id: string
    node_label: string
    entry_id: string
    reported: Pick<ReportedValue, 'value' | 'printed' | 'unit' | 'check' | 'page' | 'place' | 'file' | 'note' | 'is_zero'>
    /** kcal/mol, relative to `zero_node`. */
    own: number | null
    own_message: string | null
    own_check: string | null
  }[]
  notes: { code: string | null; message: string }[]
}

export type Concentration =
  | { kind: '1 M' }
  | { kind: 'neat'; solvent?: string | null; molarity?: number }
  | { kind: 'molar'; molarity: number }

export type NodeFields = Partial<
  Pick<
    Node,
    | 'label'
    | 'role'
    | 'charge'
    | 'multiplicity'
    | 'status'
    | 'tags'
    | 'notes'
    | 'step_id'
    | 'branch_id'
    | 'view_rotation'
    | 'concentration'
  >
>

/** A conceptual position in the mechanism, shared by all branches (D3, P2). */
export type Step = { id: string; name: string; notes: string; position: number; node_count: number }

/** A named, coloured lineage (D12). `lineage_paths` lists every chain of parents to a root. */
export type Branch = {
  id: string
  name: string
  colour: string
  status: Status
  notes: string
  parent_ids: string[]
  child_ids: string[]
  lineage_paths: string[][]
  split_node_id: string | null
  node_count: number
}

export type BranchFields = Partial<Pick<Branch, 'name' | 'colour' | 'status' | 'notes' | 'parent_ids'>>

/** A directed edge between nodes or group nodes (D3). `direct`: no TS at either end (D53). */
export type Transition = {
  id: string
  source_id: string
  target_id: string
  source_kind: 'node' | 'group'
  target_kind: 'node' | 'group'
  status: Status
  notes: string
  direct: boolean
  cross_branch: boolean
  /** D76: the side of each box the arrow leaves from and arrives at. */
  source_side: Side
  target_side: Side
  /** D69: free species that join or leave on this transition. */
  species: TransitionSpecies[]
  /** W-BALANCE when the atoms or the charge do not balance. */
  warnings: Finding[]
  /** D121: the scan paths run on this edge. Never the edge's energy (D27, EN-3). */
  scan_paths: PathOnEdge[]
  /** D264: an edge Claude proposed: its confidence (A184) and what settled it. */
  confidence: Confidence | null
  evidence: string
  /** D264: 'open' until the user accepts it; null for an edge never proposed. */
  review: 'open' | 'accepted' | null
}

/** D264, A184: how sure Claude is of an edge it proposed. */
export type Confidence = 'high' | 'medium' | 'low'

/** D121: a scan path shown on its edge. */
export type PathOnEdge = {
  node_id: string
  label: string
  /** The scan path whose movie the edge panel plays. */
  calculation_id: string | null
  /** Hartree: the path's top above its first kept point, at the path's own xTB level. */
  top: number | null
  /** D116, D118: the session's quality check; null when no job record says. */
  gate: 'passed' | 'missed' | null
  reached_end: boolean | null
  /** Å: the end's RMSD over the reacting atoms (D118), and over all atoms. */
  active_rmsd: number | null
  end_rmsd: number | null
  /** Its box is off the canvas; the chip stands for it. */
  on_edge: boolean
  /** D137: "xTB", or the program of a scan joined in the scan editor. */
  program: string
}

/** D121: a path that did not reach its end: the session's gate missed, or it said so. */
export const pathMissed = (p: PathOnEdge) => p.gate === 'missed' || p.reached_end === false

/** D121: "+12.4 kcal/mol" for a path's top, or "top n/a". */
export function pathTop(p: PathOnEdge, settings: Settings | null): string {
  if (p.top === null) return 'top n/a'
  const unit = settings?.energy_unit ?? 'kcal/mol'
  const text = formatDelta(p.top, settings)
  return `top ${p.top > 0 && !text.startsWith('-') ? '+' : ''}${text} ${unit}`
}

/** D121: the chip an edge shows for its scan paths: "xTB path · top +12.4 kcal/mol", or for
 * several "xTB paths (2) · lowest top +9.8 kcal/mol"; a joined scan names its program (D137),
 * and paths of several programs are "Scan paths (2)". */
export function pathChip(paths: PathOnEdge[], settings: Settings | null): { text: string; title: string; missed: boolean } {
  const tops = paths.filter((p) => p.top !== null)
  const lowest = tops.length ? tops.reduce((a, b) => ((b.top as number) < (a.top as number) ? b : a)) : null
  const top = lowest ? pathTop(lowest, settings) : 'top n/a'
  const programs = [...new Set(paths.map((p) => p.program || 'xTB'))]
  const name = programs.length === 1 ? `${programs[0]} path` : 'Scan path'
  const text = paths.length === 1 ? `${name} · ${top}` : `${name}s (${paths.length}) · lowest ${top}`
  const lines = paths.map(
    (p) =>
      `${p.label || 'Untitled path'}: ${pathTop(p, settings)}${pathMissed(p) ? ', did not reach end' : ''}${p.on_edge ? ' (shown on this edge only)' : ''}`,
  )
  lines.push(
    programs.every((p) => p === 'xTB')
      ? 'GFN2-xTB scan path, measured from its first kept point; not the edge’s barrier. Click to open.'
      : 'Scan path, measured from its first kept (for a scan, first converged) point at its own level; not the edge’s barrier. Click to open.',
  )
  return { text, title: lines.join('\n'), missed: paths.some(pathMissed) }
}

export type TransitionSides = Partial<Pick<Transition, 'source_side' | 'target_side'>>

export type SpeciesDirection = 'joins' | 'leaves'

/** D76: the four sides of a node or group box an arrow can use. */
export const SIDES = ['top', 'right', 'bottom', 'left'] as const
export type Side = (typeof SIDES)[number]
export const isSide = (value: unknown): value is Side => SIDES.includes(value as Side)

/** Chip text for a species on an edge: "+ propene" joins, "− 2 × C₂H₄" leaves (D69). */
export function speciesChip(entry: { direction: SpeciesDirection; count: number; label: string }): string {
  return `${entry.direction === 'joins' ? '+' : '−'} ${entry.count > 1 ? `${entry.count} × ` : ''}${entry.label}`
}

/** The species that balance a point, "+ ethylene − 2 × styrene" (D69). */
export function balanceText(species: SpeciesCount[]): string {
  return species
    .map(
      (s) =>
        `${s.count > 0 ? '+' : '−'} ${Math.abs(s.count) > 1 ? `${Math.abs(s.count)} × ` : ''}${s.label}${s.concentration ? ` (${s.concentration})` : ''}`,
    )
    .join(' ')
}

/** D160: `concentration` names a species' own concentration ("neat THF, 12.3 M"), if any. */
export type SpeciesCount = { species_id: string; label: string; count: number; concentration?: string | null }

export type TransitionSpecies = {
  species_id: string
  label: string
  formula: string | null
  direction: SpeciesDirection
  count: number
}

/** A reconnection or conformer group (D18): members and a user-chosen representative. */
export type Group = {
  id: string
  label: string
  notes: string
  step_id: string | null
  member_ids: string[]
  representative_id: string | null
  incoming_branch_ids: string[]
  outgoing_branch_id: string | null
  /** D193: the sub-investigation it and its members are on; null is the main canvas. */
  canvas_id?: string | null
  pos_x: number
  pos_y: number
  /** How the members are laid out when the group is expanded (A21). */
  layout: GroupLayout
  /** D197: its members' cards show their Boltzmann population %. */
  show_populations?: boolean
}

/** D193: a box on a canvas holding a canvas of its own, for a side mechanism. It has no energy
 * and no edge ends at it; edges to the nodes inside are drawn to it. */
export type SubInvestigation = {
  id: string
  label: string
  notes: string
  /** The canvas the box is on: another sub-investigation, or null for the main canvas. */
  parent_id: string | null
  pos_x: number
  pos_y: number
  /** The node inside whose structure the closed box shows, only as a picture. */
  face_id: string | null
  /** The boxes from the main canvas down to this one, outermost first. */
  path: string[]
  /** What it holds at any depth. */
  node_count: number
  ts_count: number
  group_count: number
  sub_count: number
}

export type SubInvestigationFields = Partial<Pick<SubInvestigation, 'label' | 'notes' | 'face_id' | 'pos_x' | 'pos_y'>>

export type SubDeletePreview = {
  nodes: number
  transition_states: number
  groups: number
  sub_investigations: number
  calculations: number
  transitions: number
}

export type GroupLayout = 'grid' | 'vertical' | 'horizontal'

export type GroupFields = Partial<
  Pick<Group, 'label' | 'notes' | 'step_id' | 'representative_id' | 'outgoing_branch_id' | 'pos_x' | 'pos_y' | 'layout' | 'show_populations'>
>

export type Canvas = {
  nodes: Node[]
  /** Free species (D69), listed beside the canvas rather than drawn on it. */
  species: Node[]
  steps: Step[]
  branches: Branch[]
  transitions: Transition[]
  groups: Group[]
  /** D85: notes pinned to a corner of a node's card. */
  notes: Note[]
  /** D193: boxes holding canvases of their own; absent in a read-only copy made before them. */
  sub_investigations?: SubInvestigation[]
}

export const NOTE_CORNERS = ['top-left', 'top-right', 'bottom-left', 'bottom-right'] as const
export type NoteCorner = (typeof NOTE_CORNERS)[number]
export const NOTE_CORNER_LABEL: Record<NoteCorner, string> = {
  'top-left': 'Top left',
  'top-right': 'Top right',
  'bottom-left': 'Bottom left',
  'bottom-right': 'Bottom right',
}
export const NOTE_COLOURS = ['yellow', 'blue', 'green', 'pink', 'grey'] as const
export type NoteColour = (typeof NOTE_COLOURS)[number]
/** D87: on the corner, or floating apart from it with or without a line to it. */
export const NOTE_PLACEMENTS = ['corner', 'line', 'free'] as const
export type NotePlacement = (typeof NOTE_PLACEMENTS)[number]
export const NOTE_PLACEMENT_LABEL: Record<NotePlacement, string> = {
  corner: 'On the corner',
  line: 'Floating, with a line to the corner',
  free: 'Floating, no line',
}

/** D85: a note pinned to a node's card. `body` is cleaned HTML (services/notes.py); a
 * picture in it is `<img data-note-image="<sha256>">`. */
export type Note = {
  id: string
  node_id: string
  corner: NoteCorner
  colour: NoteColour
  title: string
  body: string
  collapsed: boolean
  width: number
  /** D87: where it is drawn; floating, its corner facing the card's corner sits `offset_x`,
   * `offset_y` px outward from it, and it moves with the card. */
  placement: NotePlacement
  offset_x: number
  offset_y: number
  /** Set once resized; null fits its text. */
  height: number | null
  created_at: string
  updated_at: string
}

export type NoteLayout = Pick<Note, 'collapsed' | 'width' | 'height' | 'placement' | 'offset_x' | 'offset_y'>
export type NoteFields = Partial<Pick<Note, 'corner' | 'colour' | 'title' | 'body'> & NoteLayout>

export type NodeDeletePreview = {
  node: string
  calculations: number
  transitions: { id: string; source_id: string; target_id: string }[]
  /** D69: transitions a free species is taken off when it is deleted. */
  species_on: { id: string; source_id: string; target_id: string }[]
}

export type GroupDeletePreview = {
  members: { id: string; label: string; calculation_count: number }[]
  calculations: number
  group_transitions: number
  all_transitions: number
}

export type Modes = { xyz: string; frequencies: number[]; order: number[]; modes: number[][][] }

/** D101: one structure of an optimization or scan, turned onto the calculation's final geometry;
 * `stage` is the stage of an xTB scan path that names its stages (D112). */
export type StepFrame = {
  geometry: GeometryRows
  energy: number | null
  point: number | null
  converged: boolean
  stage: number | null
  /** D117: left out of the scan path by hand. */
  removed: boolean
  /** D123b: the convergence criteria the optimizer printed for this structure. */
  criteria: Criterion[]
}
/** D123b: one convergence criterion; `threshold` null for one only reported (predicted ΔE). */
export type Criterion = { name: string; value: number; threshold: number | null; converged: boolean | null; unit: string }
/** D117: where removed points leave a gap between two kept frames (0-based frame indices). */
export type TrimCut = { before: number; after: number; removed: number; jump: number | null; large: boolean }
/** D117: a scan path over its kept points. `top` is the frame the node takes, `shown` the frame
 * the calculation stands for; `automatic` when they are the same, so a trim moves it along. */
export type Trim = {
  removed: number[]
  kept: number
  top: number
  shown: number | null
  automatic: boolean
  barrier: number | null
  cuts: TrimCut[]
  spikes: number[]
  first_removed: boolean
  last_removed: boolean
}
/** `in_place`: "Use this structure" changes the node itself (a scan path node), not a derived one (D112). */
/** D219: a 2D grid scan's two coordinates and, per scan point (index point - 1), its cell. */
export type StepGrid = {
  coordinates: { name: string; unit: string; values: number[] }[]
  cells: [number, number][]
}

export type Steps = {
  scan: 'relaxed' | 'rigid' | null
  points: number
  frames: StepFrame[]
  in_place: boolean
  trim: Trim | null
  grid?: StepGrid | null
}

/** D131: an IRC direction as the program labels it; "forward" follows the imaginary mode as
 * printed, whose sign is arbitrary. */
export type IrcDirection = 'forward' | 'reverse'
/** One point of a TS node's IRC path; `coordinate` is the app's mass-weighted distance along
 * the path from the TS in amu½·bohr, negative on the reverse side. */
export type IrcPoint = {
  side: 'ts' | IrcDirection
  number: number
  coordinate: number
  program_coordinate: number | null
  energy: number | null
  /** Hartree, to the TS point of the same file. */
  relative: number | null
  rows: GeometryRows
  calculation_id: string
  file: string
}
/** One imported file of a node's IRC. */
export type IrcPart = {
  source_file_id: string | null
  file: string
  part: 'path' | 'end'
  direction: IrcDirection | 'both'
  calculation_ids: string[]
  types: string[]
  program: string
  level: string
  termination: string
  imported_at: string
  /** False: a later IRC in the same direction started again from the TS and replaced it. */
  used: boolean
  note: string
  /** How each direction ended: minimum, max_points, complete or stopped. */
  endings: Partial<Record<IrcDirection, string>>
  max_points: number | null
  points: Partial<Record<IrcDirection, number>>
}
export type IrcValue = { value: number | null; relative: number | null; message: string | null }
export type IrcEndPoint = {
  direction: IrcDirection
  optimization_id: string | null
  frequency_id: string | null
  level: string
  converged: boolean | null
  imaginary: number | null
  /** Å: the optimization's first structure to the IRC's last point. */
  start_rmsd: number | null
  values: Record<'E' | 'G' | 'G_qh', IrcValue>
}
export type IrcSide = {
  direction: IrcDirection
  ending: string | null
  max_points: number | null
  points: number
  last_relative: number | null
  end_point: IrcEndPoint | null
  connection: IrcConnection | null
  same_as: { node_id: string; label: string; rmsd: number }[]
}
/** A node on an edge touching the TS, compared with one end of its IRC (D132). */
export type IrcNeighbour = {
  node_id: string
  label: string
  edge: string // 'incoming' or 'outgoing'
  rmsd: number | null
  rmsd_all: number | null
  same_bonds: boolean
  note: string
}
export type IrcConnection = {
  verdict: string // 'connects', 'elsewhere' or 'no_neighbours'
  /** 'optimized end point' or 'last IRC point': the structure compared. */
  judged_on: string
  node_id: string | null
  label: string
  rmsd: number | null
  atoms: number
  neighbours: IrcNeighbour[]
}
export type Irc = {
  node_id: string
  label: string
  is_ts: boolean
  parts: IrcPart[]
  points: IrcPoint[]
  sides: IrcSide[]
  ts_energy: number | null
  ts_values: Record<string, Record<'E' | 'G' | 'G_qh', { value: number | null; message: string | null }>>
  warnings: string[]
  /** The direction drawn on the left: the one leading to the TS's incoming edge (Q39). */
  left: IrcDirection
}
export type IrcSummary = {
  is_ts: boolean
  count: number
  paths: Record<IrcDirection, number>
  optimizations: Record<IrcDirection, number>
  frequencies: Record<IrcDirection, number>
}

/** D123c: a file read for the Inspect window: on this computer (`server` null) or on a server. */
/** A file on this computer or a server, or (D220) a local job of the investigation (`job`, its id;
 * `path` is then only a name to show while it is read). */
export type InspectTarget = { path: string; server?: string | null; job?: string | null }
/** One job step of an inspected file; `job_type` "structures" for an xyz file,
 * "crystal_molecule" for each molecule of a CIF (D234). */
export type InspectStep = {
  index: number
  job_type: string
  route: string
  method: string | null
  basis: string | null
  charge: number | null
  multiplicity: number | null
  termination: 'normal' | 'abnormal'
  energy: number | null
  optimization_converged: boolean | null
  frequencies: number[]
  imaginary: number
  scan: 'relaxed' | 'rigid' | null
  points: number
  frames: StepFrame[]
  modes: Modes | null
  missing: string[]
  /** D219: a 2D grid scan's coordinates and cells (D220: every cell while the grid still runs) */
  grid?: StepGrid | null
}
export type Inspection = {
  id: string
  name: string
  /** Where the file is, as an import records it (saga:/cluster/… on a server). */
  path: string
  server: string | null
  server_name: string | null
  size: number
  /** When it was read (seconds since 1970). */
  read_at: number
  program: string
  version: string | null
  warnings: string[]
  steps: InspectStep[]
  /** D220: a local job's status, read with its steps */
  job?: LocalJob | null
}

/** D135: a file for the scan editor: on this computer, on a logged-in server, or an imported
 * scan's stored copy (`calculation`). */
export type ScanEditorTarget = { path?: string; server?: string | null; calculation?: string | null }
export type ScanPoint = {
  geometry: GeometryRows
  energy: number | null
  /** The scanned coordinate on this structure (Å or degrees). */
  value: number
  number: number
  structure: number
  /** A joined scan read back: where the point came from. */
  source: string
}
export type EditorScan = {
  key: string
  file: string
  path: string
  server_name: string | null
  step: number
  steps: number
  program: string
  version: string | null
  level: string
  basis_named: boolean
  /** D167: the scans the chart draws against one energy zero share it. */
  energy_group: string
  charge: number | null
  multiplicity: number | null
  atoms: number[]
  coordinate: string
  unit: string
  /** "file" when the file names the coordinate, "structures" when it was found from them. */
  found_by: 'file' | 'structures'
  left_out: number
  ended: boolean
  joined: boolean
  /** D136: the file runs the scan again after it; only its first run is read. */
  restarted: boolean
  /** D136: whose atom order its points were put in, when they were. */
  renumbered: string
  points: ScanPoint[]
}
/** D136: two branches of one coordinate whose energies cross; `a` is lower before `x`. */
export type ScanCrossing = { a: string; b: string; x: number; rmsd: number | null; text: string }
export type ScanEditorState = {
  id: string
  scans: EditorScan[]
  /** The scans the files just added hold. */
  added: string[]
  problems: { path: string; problem: string }[]
  crossings: ScanCrossing[]
  /** What matching atoms did. */
  note?: string | null
  /** D138: after a refresh, the path's pieces moved onto the points read again. */
  pieces?: ScanPiece[] | null
}
/** D136: a finer scan that fits inside the path. */
export type ScanOffer = { scan: string; points: number; replaced: number; low: number; high: number; text: string }
/** D136: a scan's point fitted onto the first compared. */
export type ComparedPoint = {
  scan: string
  index: number
  geometry: GeometryRows
  energy: number | null
  value: number
  rmsd: number | null
}
export type JoinRequest = {
  pieces: ScanPiece[]
  add?: string | null
  chain?: string[] | null
  replace?: string | null
  between?: [number, number] | null
  crossing?: ScanCrossing | null
}
/** A run of one scan's points, from `first` to `last` (reversed when `last` is before it). */
export type ScanPiece = { scan: string; first: number; last: number }
export type JoinedFrame = {
  geometry: GeometryRows
  energy: number | null
  x: number
  piece: number
  scan: string
  index: number
  number: number
  structure: number
  source: string
}
export type JoinMark = {
  at: number
  kind: 'join' | 'shared' | 'energies' | 'jump' | 'step' | 'back' | 'closed'
  text: string
  warning: boolean
}
export type JoinedPath = {
  pieces: ScanPiece[]
  /** What adding or chaining scans did. */
  notes: string[]
  frames: JoinedFrame[]
  axis: 'coordinate' | 'path'
  atoms: number[]
  unit: string
  label: string
  joins: {
    after: number
    at: number
    shared: boolean
    rmsd: number | null
    rmsd_active: number | null
    energy_difference: number | null
    ok: boolean
  }[]
  marks: JoinMark[]
  top: number | null
  /** kcal/mol, the top above the first frame. */
  barrier: number | null
  level: string
  level_notes: string[]
  /** Why these pieces cannot be joined (another level, other atoms). */
  blocked: string | null
  /** The scan whose atoms are numbered in another order, to be matched. */
  mismatch: string | null
  offers: ScanOffer[]
  /** The file Save writes. */
  text: string
}

/** D80: all atoms (when they correspond), chosen atoms, or the stored coordinates. */
export type OverlayAlign = 'all' | 'atoms' | 'none'

export type OverlayRequest = {
  node_ids: string[]
  reference_id?: string | null
  align: OverlayAlign
  /** 1-based atom numbers of the full structure, per node, paired in order. */
  atoms?: Record<string, number[]>
  allow_mirror?: boolean
}

export type OverlayStructure = {
  node_id: string
  label: string
  /** As placed on the reference. */
  xyz: string
  reference: boolean
  /** False when only the centres were matched, or nothing was moved. */
  rotated: boolean
  rmsd_atoms: number | null
  rmsd_all: number | null
  mirrored: boolean
}

export type Overlay = { align: OverlayAlign; structures: OverlayStructure[] }

/** D113: the end's atoms matched to the start's numbering. Atom numbers are 1-based, of the
 * full structure; bonds and centres are in the start's numbering. */
export type AtomMatch = {
  start_id: string
  end_id: string
  /** For each start atom in order, the end's atom matched to it. */
  mapping: number[]
  rmsd: number
  formed: [number, number][]
  broken: [number, number][]
  inverted: number[]
  /** [start atom, end atom] pairs fixed by hand. */
  fixed: [number, number][]
  same_numbering: boolean
  confident: boolean
  doubts: string[]
  start_xyz: string
  end_xyz: string
  /** The end in the start's order, placed on the start. */
  renumbered_xyz: string
}

/** D114: one end of a scan path; a group end stands for one of its members. */
export type ScanPathEnd = {
  node_id: string
  label: string
  role: Role
  group_id: string | null
  group_label: string | null
  members: { id: string; label: string }[]
}

export type ScanPathCoordinate = {
  kind: 'distance' | 'angle' | 'dihedral'
  /** 1-based, in the start's numbering. */
  atoms: number[]
  ticked: boolean
  why: string
  start_value: number
  end_value: number
}

export type ScanPathTsEnd = {
  end: 'start' | 'end'
  node_id: string
  label: string
  /** cm⁻¹, negative; null for a guess. */
  imaginary: number | null
  guess: boolean
  frequency_job: boolean
  suggested: ScanPathCoordinate[]
}

/** D120: a free species joining or leaving along a scan path, in the start's numbering. */
export type ScanPathSpecies = {
  node_id: string
  label: string
  direction: 'joins' | 'leaves'
  /** The end where it is bound. */
  bound: 'start' | 'end'
  atoms: number[]
  bonds: [number, number][]
  anchor: number[]
  clearance: number
  pull: number
  closest: number
  separated_xyz: string
  bound_xyz: string
}

export type ScanPathPlan = {
  start: ScanPathEnd
  end: ScanPathEnd
  edge_id: string
  match: AtomMatch
  charge: number
  multiplicity: number
  solvent: string | null
  solvents: string[]
  ts_ends: ScanPathTsEnd[]
  /** D116: e.g. no bond forms or breaks between the ends. */
  warnings: string[]
  species: ScanPathSpecies | null
}

export type ScanPathRequest = {
  start_id: string
  end_id: string
  pairs?: [number, number][]
  start_member_id?: string | null
  end_member_id?: string | null
  /** D120: the separated species' closest contact with the complex, Å. */
  clearance?: number
}

/** D318: what a CREST conformer search runs with (the local job's and the cloud job's record). */
export type ConformerSearchSpec = {
  level: 'gfn2' | 'gxtb'
  level_label: string
  solvent: string | null
  solvent_note: string
  window: number
  charge?: number
  multiplicity?: number
}

/** D93: a calculation job handed to a Claude Code cloud session, as the app records it. */
export type CloudJob = {
  id: string
  name: string
  created: string
  status: 'draft' | 'starting' | 'waiting_for_answer' | 'launch_failed' | 'running' | 'finished' | 'fetched'
  session_url: string | null
  launch_error: string | null
  warning: string | null
  fetch_error: string | null
  result: { status?: string; summary?: string } | null
  result_branch?: string | null
  /** the launch's screen while it waits for an answer in the Claude panel */
  question?: string | null
  kind?: string
  /** D318e: a job made before D318 cannot be started or restarted; why */
  start_refused?: string | null
  /** D318: a CREST conformer search: its choices, and the node it searched */
  conformer_search?: ConformerSearchSpec | null
  node_id?: string
  node_label?: string
  scan_path?: { start_id: string; end_id: string; start_label: string; end_label: string }
  /** D115: the node a scan path's result was imported as */
  imported?: { node_id: string; at: string; present?: boolean } | null
  /** D115: why the path could not be imported; the app does not try again by itself */
  import_error?: string | null
}

/** D318: the Conformer search dialog's plan for a node. */
export type ConformerPlan = {
  node_id: string
  node_label: string
  atoms: number
  charge: number
  multiplicity: number
  window: number
  max_window: number
  crest_version: string
  levels: {
    value: 'gfn2' | 'gxtb'
    label: string
    solvent: string | null
    solvent_note: string
    local_available: boolean
    local_reason: string | null
  }[]
  where: { value: 'local' | 'cloud'; label: string; available: boolean; reason: string | null }[]
}

/** D213: the tools for calculations on this computer, as the settings section shows them. */
export type LocalTools = {
  supported: boolean
  platform: string | null
  folder: string
  installed: boolean
  up_to_date: boolean
  versions: Record<string, string>
  installed_at: string | null
  install: { state: 'idle' | 'running' | 'done' | 'failed'; step: string; error: string | null; seconds: number | null }
  cores: number
  memory_mb: number
  default_cores: number
  default_memory_mb: number
  logical_cores: number
  total_memory_mb: number | null
  /** D216: g-xTB, an optional install of its own */
  gxtb: {
    supported: boolean
    installed: boolean
    version: string | null
    up_to_date: boolean
    install: { state: 'idle' | 'running' | 'done' | 'failed'; step: string; error: string | null }
  }
  /** D318: whether CREST conformer searches run on this computer, per level, and why not */
  crest: {
    supported: boolean
    available: boolean
    reason: string | null
    version: string
    levels: { value: 'gfn2' | 'gxtb'; label: string; available: boolean; reason: string | null }[]
  }
  /** D237: MACE-OMOL-0, an optional install of its own (its environment and the model) */
  mace: {
    supported: boolean
    installed: boolean
    version: string | null
    up_to_date: boolean
    versions: Record<string, string>
    licence: { name: string; url: string; summary: string }
    accepted_at: string | null
    download_mb: number
    install: { state: 'idle' | 'running' | 'done' | 'failed'; step: string; error: string | null; seconds: number | null }
  }
  /** D318b: the Scan path dialog's methods, each available or not with the reason and its time at most */
  scan_path?: {
    methods: { value: string; label: string; available: boolean; reason: string | null; estimate: ScanPathEstimate | null }[]
    default: string
    points: number
    max_points: number
    budget_s: number
    max_strategies: number
  }
  /** D238: a TS guess's estimate for the `atoms` asked about, when MACE-OMOL-0 is installed */
  ts_guess?: { seconds_per_step: number; gradients: number; seconds: number; correction_seconds: number } | null
  /** D240: the single point levels, the default first, each with its estimate for `atoms` */
  single_point_levels?: SinglePointLevel[]
  /** D261: the levels "Fix imaginary mode" runs at, as a calculation's program and method */
  fix_mode_levels?: { method: string; program: string; label: string }[]
  /** the methods a refine offers: value for the request, label to show */
  methods: {
    value: string
    label: string
    /** D214: r2SCAN-3c on a core of the molecule, GFN2-xTB on the rest */
    layered: boolean
    /** for the `atoms` asked about: seconds per step and in all, measured on this computer or not */
    estimate: Estimate | null
  }[]
}

/** D318b: a scan path's time at most; `seconds` is capped by the budget */
export type ScanPathEstimate = {
  seconds: number
  all_strategies_s: number
  capped: boolean
  budget_s: number
  max_strategies: number
  points: number
  strategies: { strategy: string; label: string; seconds: number }[]
}

type Estimate = { seconds_per_step: number; steps: number; seconds: number; measured: boolean }

/** D240: a level a single point on this computer offers */
export type SinglePointLevel = {
  value: string
  label: string
  note: string
  default: boolean
  /** one single point's seconds for the `atoms` asked about, measured on this computer or not */
  estimate: { seconds: number; measured: boolean } | null
}

/** D214: the DFT core of an ONIOM refine, atoms counted from 0. */
export type LocalCore = {
  core: number[]
  links: { inner: number; outer: number; g: number }[]
  suggested: boolean
  atoms: number
  model_size: number
  warnings: string[]
  errors: string[]
  estimate: Estimate
  /** D215: the atoms the node's own imaginary mode moves most (from 0), if it has one */
  mode_atoms: number[]
}

/** D213: what a local refine holds: atoms counted from 0; a null value holds the current one. */
export type LocalConstraints = {
  frozen?: number[]
  distances?: { atoms: number[]; value: number | null }[]
  angles?: { atoms: number[]; value: number | null }[]
  dihedrals?: { atoms: number[]; value: number | null }[]
}

/** D218: a relaxed scan; every coordinate goes from its start to its end over the same points. */
export type LocalScan = {
  coordinates: {
    kind: 'distance' | 'angle' | 'dihedral'
    atoms: number[]
    start: number
    end: number
    /** D219: a grid coordinate's own points */
    points?: number
  }[]
  /** a concerted scan's points; a grid's points in all */
  points: number
  /** D219: every pair of two coordinates' values */
  grid?: boolean
}

/** D213: a calculation run on this computer, folder local-jobs/<id>/. */
/** D215: the imaginary frequencies (cm⁻¹) of a Hessian, the atoms its first imaginary mode
 * moves most (from 0), and whether that mode stays on the reacting atoms. */
export type ModeCheck = {
  imaginary: number[]
  lowest: number[]
  atoms?: number[]
  share_on_reacting?: number
  on_reacting?: boolean
  /** D217: the first imaginary mode at the result, [atom][xyz], to animate */
  mode?: number[][]
}

/** D238: a TS guess's two ends and the bonds that change, atoms counted from 0. */
export type TsGuessSpec = {
  start_id: string
  end_id: string
  start_label: string
  end_label: string
  edge_id: string
  formed: number[][]
  broken: number[][]
  reacting: number[]
  method_label: string
  match_rmsd: number
  /** D239: the saddle corrected with PBE single points as well */
  correct?: 'pbe' | 'stub'
}

/** D238: what a TS guess found: the IDPP band (kcal/mol from its lowest image), the changing
 * bonds' lengths (Å) at the ends and the saddle, and its warnings. */
export type TsGuessFound = {
  band: { kcal: number[]; top: number; maxima: number[] } | null
  bonds: { atoms: number[]; start: number; saddle: number; end: number }[] | null
  warnings: string[] | null
  converged: boolean | null
  saddle_kcal: number | null
  /** D239: the bond held (from 0), each frame's length (Å) and single point (kcal/mol from the
   * lowest), the frame picked */
  correction?: {
    level: string
    bond?: number[]
    frames?: { value: number; kcal: number; converged: boolean }[]
    picked?: number
    warnings: string[]
  } | null
}

export type LocalJob = {
  id: string
  kind: 'refine' | 'ts_guess' | 'single_point' | 'follow_mode' | 'conformer_search'
  /** D318: a CREST conformer search's choices, and its ensemble file once it has one */
  conformer_search?: ConformerSearchSpec | null
  ensemble_path?: string | null
  /** D240: a single point's level */
  single_point?: { level: string; label: string } | null
  /** D238: a TS guess between two structures joined by an edge */
  ts_guess?: TsGuessSpec | null
  /** D297: a scan path between two structures joined by an edge, put on the edge when imported */
  scan_path?: { start_id: string; end_id: string; start_label: string; end_label: string; edge_id: string } | null
  node_id: string
  node_label: string
  method: string
  level: string
  charge: number
  multiplicity: number
  cores: number
  memory_mb: number
  atoms: number
  created: string
  constraints: LocalConstraints | null
  /** D215: a transition state search, and the atoms that react */
  transition?: boolean
  reacting?: number[] | null
  /** D318a: the method of the TS search's starting Hessian and final check, always named */
  ts_hessian_label?: string
  ts_check_label?: string
  /** D218: a relaxed scan, imported as a node of its own */
  scan?: LocalScan | null
  /** D318b: a scan path's recipe, the strategies it will try in order */
  recipe?: { strategies: { name: string; label?: string }[]; budget_s?: number } | null
  /** D260: a result that would replace the node's geometry at its level waits for a choice */
  replace?: boolean
  replace_offer?: ReplacePlan | null
  awaiting_choice?: boolean
  /** D261: a "Fix imaginary mode" job: the frequency job it follows and its imaginary mode */
  fix_mode?: FixModeSpec | null
  /** D263c: a mode-follow job: the TS's frequency job, its mode, shift, steps and folder */
  follow_mode?: FollowModeSpec | null
  /** D263c: a result that is information only (a mode-follow): never imported */
  nothing_to_import?: boolean
  /** D258: the structure the job started from, when not the node's coordinates */
  start?: { from: 'geometry' | 'structure'; calculation_id?: string; label: string | null } | null
  status:
    | 'starting'
    | 'queued'
    | 'running'
    | 'cancelling'
    | 'converged'
    | 'not_converged'
    | 'failed'
    | 'cancelled'
    | 'stopped'
  active: boolean
  importable: boolean
  progress: {
    cycle: number
    energy: number | null
    max_gradient: number | null
    energies: number[]
    started_at: string | null
    heartbeat_at: string | null
    /** D215: a Hessian being computed, e.g. "Starting Hessian 12/27" */
    phase?: string | null
    /** D220: the SCF of the DFT step Psi4 is computing */
    scf?: { iteration: number; delta_e: number | null; converged: boolean } | null
  }
  result?: {
    state: string
    energy: number | null
    cycles: number | null
    elapsed_s: number | null
    error: string | null
    program: string | null
    level: string | null
    ts_check?: { start?: ModeCheck; end?: ModeCheck; level?: string } | null
    /** D217: frequencies computed at the result, imported as a frequency calculation */
    frequencies?: { level: string; imaginary: number[]; count: number } | null
    /** D217: the final structure, sent when the result's TS check has a mode to animate */
    final_xyz?: string | null
    /** D238: what a TS guess found */
    ts_guess?: TsGuessFound | null
    /** D261: the tries along the imaginary mode and the one kept */
    fix_mode?: FixModeFound | null
    /** D263c: how each end of the mode relaxed */
    follow_mode?: {
      wavenumber: number | null
      shift: number
      steps: number
      ends: Record<'+' | '-', { shift: number; converged: boolean; cycles: number; energy: number | null }>
    } | null
    /** D318b: a scan path's tries, the one imported and whether it passed the gate */
    recipe?: {
      tries: { strategy: string; label: string; seconds?: number; points?: number; passed: boolean; problems?: string[] }[]
      picked: number
      strategy: string
      gate: 'passed' | 'missed'
      budget_s?: number
      out_of_time?: boolean
    } | null
    /** D318: the ensemble CREST wrote */
    conformer_search?: (ConformerSearchSpec & { conformers: number; lowest_energy: number | null; ensemble: string }) | null
    /** D218: a scan's points: the coordinates' values, the energy and whether it converged */
    scan?: {
      coordinates: LocalScan['coordinates']
      points: { values: number[]; energy: number | null; converged: boolean }[]
    } | null
  }
  imported?: {
    node_id: string
    derived: boolean
    calculation_ids: string[]
    at: string
    present?: boolean
    /** D239: the corrected TS guess's own node */
    corrected_node_id?: string
    /** D260: it replaced the node's geometry at its level */
    replaced?: boolean
  } | null
  import_error?: string | null
}

/** D261: what a "Fix imaginary mode" job follows. */
export type FixModeSpec = {
  calculation_id: string
  wavenumber: number
  imaginary: number[]
  shifts: number[]
  start_energy: number | null
}

/** D261: its tries (signed shift in Å along the mode) and the one kept. */
export type FixModeFound = {
  wavenumber: number | null
  tries: { shift: number; converged: boolean; energy: number | null; cycles: number; imaginary: number[] | null }[]
  kept: number
  fixed: boolean
  start_energy: number | null
  change_kcal: number | null
}

/** D263c: what a mode-follow job follows. */
export type FollowModeSpec = {
  calculation_id: string
  level: string | null
  ts_node_id: string
  ts_label: string
  wavenumber: number
  imaginary: number[]
  shift: number
  steps: number
  folder: string | null
}

/** D263c, A184: a structure one end of a mode-follow matches: a node, or a file of its folder. */
export type FollowModeMatch = { rmsd: number; renumbered?: boolean } & (
  | { node_id: string; label: string; role: string | null }
  | { path: string; step: number }
)

/** D263c, A184: the ends of a finished mode-follow, matched against the nodes, with the verdict. */
export type FollowModeEnds = {
  job_id: string
  ts: { node_id: string; label: string; calculation_id: string; level: string | null; wavenumber: number }
  ends: Record<
    '+' | '-',
    {
      shift: number
      converged: boolean
      cycles: number
      energy: number | null
      formed: { bond: string; ts: number; end: number }[]
      broken: { bond: string; ts: number; end: number }[]
      matches: FollowModeMatch[]
      files?: FollowModeMatch[]
      node_made?: string
    }
  >
  outcome: 'links' | 'one_end' | 'none' | 'ambiguous' | 'same_structure'
  verdict: string
  confidence: 'high' | null
  flags: string[]
}

/** FR-3D-07: a named list of alignment atoms per node. */
export type AlignmentSet = { id: string; name: string; atoms: Record<string, number[]> }

/** D81: one node's atoms in a steric profile, 1-based numbers of the full structure. The
 * z-axis and xz-plane atoms orient the sphere (both or neither). */
export type StericAtoms = { centre: number[]; z_axis: number[]; xz_plane: number[]; excluded: number[] }

export type StericRadii = 'bondi' | 'crc'

export type StericSettings = {
  radius: number
  radii: StericRadii
  radii_scale: number
  include_hydrogens: boolean
  mesh: number
  /** The map's colour scale runs from −limit to +limit Å; null means the sphere radius. */
  map_limit: number | null
}

export type StericValues = {
  buried_percent: number
  buried_volume: number
  sphere_volume: number
  atoms_counted: number
  /** NE, NW, SW, SE; null without an orientation. */
  quadrants: Record<string, number> | null
  /** NE+, NE-, …: the quadrant above (+) or below (−) the xy-plane. */
  octants: Record<string, number> | null
  /** Elements the radii table lacks; morfeus uses 2.0 Å for them. */
  missing_radii: string[]
}

export type StericProfile = StericSettings & {
  id: string
  name: string
  atoms: Record<string, StericAtoms>
  /** The last result per node; `stale` says why it is out of date. */
  results: Record<string, { values: StericValues; computed_at: string | null; stale: string | null }>
}

/** A steric map: heights z (Å) over the grid, rows along y from −r, columns along x. */
export type StericMap = { x: number[]; z: (number | null)[][]; limit: number }

export type StericComputed = {
  node_id: string
  label: string
  values: StericValues | null
  map: StericMap | null
  error: string | null
  computed_at: string | null
}

export type StericProfileFields = Partial<StericSettings> & {
  name?: string
  atoms?: Record<string, StericAtoms | { same_as: string } | null>
}

export type HistoryEntry = {
  id: number
  timestamp: string
  record_type: string
  record_id: string
  // split, reconnect, add_members, remove_member and dissolve are the structural actions INV-3
  // records as one entry each
  // undo_import (one file) and undo (a batch) undo an import (D102); merge and undo_merge are a
  // playground's merge into this investigation and its undo (D235h, D235j); detach is this
  // investigation made from a playground (D236); merge_nodes and undo_merge_nodes are two nodes
  // merged and that merge undone (D262); archive and undo_archive are an Apply report of the
  // Archive window and its undo (D315c)
  action:
    | 'create'
    | 'update'
    | 'delete'
    | 'split'
    | 'reconnect'
    | 'add_members'
    | 'remove_member'
    | 'dissolve'
    | 'undo_import'
    | 'remove_calculations'
    | 'saga_geometry_replaced'
    | 'undo'
    | 'merge'
    | 'undo_merge'
    | 'detach'
    | 'merge_nodes'
    | 'undo_merge_nodes'
    | 'archive'
    | 'undo_archive'
  field: string | null
  old_value: unknown
  new_value: unknown
  source: string
  /** D102: the entry's import can still be undone, one file or a whole batch; D235j: a
   * playground's merge that can still be undone; D262h: two nodes' merge that can still be undone */
  undo?: 'import' | 'batch' | 'merge' | 'node_merge' | 'archive' | null
}

/** D102: what undoing one imported file removes and puts back. */
export type UndoFile = {
  source_file_id: string
  file: string
  blockers: string[]
  calculations: { type: string; level: string; step: number; node_id: string }[]
  deleted: { id: string; label: string }[]
  group: { id: string; label: string } | null
  restored: { node_id: string; label: string; field: string }[]
  kept: { node_id: string; label: string; field: string; value: unknown }[]
  tags: { node_id: string; label: string; removed: string[]; added: string[] }[]
  /** D321: what else names a node the undo deletes, a sentence each; it does not block the undo. */
  affected: string[]
}

export type UndoPreview = {
  kind: 'import' | 'batch'
  folder: string | null
  blockers: string[]
  files: UndoFile[]
}

/** D235j: what undoing a playground's merge removes, brings back and puts back, or what blocks it. */
export type MergeUndo = {
  name: string
  blockers: string[]
  /** What the merge added, removed again. */
  removed: string[]
  /** What the merge removed, brought back. */
  restored: string[]
  /** Records whose fields the merge changed, put back as they were. */
  put_back: { label: string; fields: string[] }[]
  /** Fields changed again after the merge, kept as they are. */
  kept: { label: string; field: string }[]
  counts: { removed: number; restored: number; put_back: number; kept: number }
  backup: string | null
  /** The playground is still there and can be merged again. */
  playground_back: boolean
  history_id: number | null
  /** D311: Saga jobs moved (or, in the preview, to be moved) back to the playground. */
  saga_back?: number
}

/** D262h: what undoing a merge of two nodes brings back, or what blocks it. */
export type NodeMergeUndo = {
  entry_id: number
  into_id: string
  from_id: string
  from_label: string
  into_label: string
  blockers: string[]
  /** Calculations going back to the merged node. */
  calculations: number
  /** Edges moved back or brought back. */
  edges: number
  /** Other records put back. */
  records: number
}

export type RecentInfo = {
  name: string | null
  opened: string | null
  nodes: number | null
  branches: number | null
}

export type Settings = {
  energy_unit: string
  energy_units: string[]
  energy_factors: Record<string, number>
  recent: string[]
  /** D182: name, last opened (UTC) and counts of each recent folder, by its path in `recent`, as
   * of its last open or close; a field is missing for a folder an older version opened. */
  recent_info: Record<string, RecentInfo>
  /** D229: the folders in `recent` that no longer hold an investigation. */
  recent_missing: string[]
  last_device: string
  /** D78: the folder a file was last picked from in the import dialog ("" when none or gone). */
  last_import_folder: string
  geometry_tolerance: number
  duplicate_tolerance: number
  energy_decimals: Record<string, number>
  /** D159: the open investigation's G_qh temperature and cutoff and standard state
   * (`thermo_scope` "investigation"), or with none open the defaults for new ones ("app"). */
  qh_temperature: number
  qh_cutoff: number
  /** D95: the standard state of G and G_qh; "1 M" adds RT ln(V_m / 1 L mol⁻¹) per molecule. */
  standard_state: StandardState
  standard_states: StandardState[]
  thermo_scope: 'investigation' | 'app'
  /** D159: what a new investigation starts with (the app's settings). */
  thermo_defaults: { qh_temperature: number; qh_cutoff: number; standard_state: StandardState }
  /** D160: the neat solvents a free species' concentration offers, in mol/L at 20 °C. */
  solvents?: { name: string; molarity: number }[]
  /** D34: how many of the lowest CREST conformers are ticked on import. */
  crest_count: number
  /** Hydrogens drawn in the 3D views and on structure cards. */
  hydrogens: HydrogenMode
  hydrogen_modes: HydrogenMode[]
  /** D84: the colours of the steric maps. */
  steric_colours: StericColours
  /** D209: room between two joined boxes when Tidy uses springs, in px. */
  tidy_arrow_room: number
  /** D278e: hours without use before the app logs out of a server (A69), and their bounds. */
  idle_hours: number
  idle_hours_range: [number, number]
  /** D185: the app's colours: light, dark or as the system prefers. */
  theme: ThemeChoice
  themes: ThemeChoice[]
  /** D106: how energy profiles are drawn, and the presets the style dialog offers. */
  profile_style: ProfileStyle
  profile_presets: Record<'screen' | 'publication', ProfileStyle>
}

/** D106: how an energy profile is drawn, in the app and in the PNG and SVG saved from it. The
 * backend keeps each value within its choices and bounds (`settings.clean_profile_style`). */
export type ProfileStyle = {
  width: number
  height: number
  font: 'system' | 'arial' | 'helvetica' | 'times'
  font_size: number
  colours: 'branch' | 'colour-blind' | 'grey' | 'black'
  text: 'soft' | 'black'
  level_width: number
  level_thickness: number
  connector: 'straight' | 'curved'
  dash: 'solid' | 'dashed' | 'dotted' | 'by-pathway'
  connector_width: number
  value_position: 'above' | 'below' | 'hidden'
  name_position: 'below' | 'above' | 'bottom' | 'hidden'
  brackets: 'none' | 'round' | 'square'
  decimals: 'unit' | '0' | '1' | '2' | '3'
  title: boolean
  legend: 'top-right' | 'top-left' | 'hidden'
  grid: boolean
  y_axis: boolean
  step_names: boolean
  /** D108: the "no TS" tag on a direct connection's connector. */
  edge_tags: boolean
  background: 'white' | 'none'
  png_scale: number
}

export type Level = {
  id: string
  label: string
  program: string
  method: string
  basis: string
  dispersion: string
  solvation_model: string
  solvent: string
}

export type LevelFields = Pick<Level, 'method' | 'basis' | 'dispersion' | 'solvation_model' | 'solvent'>

/** D94: a saved custom basis set (FR-CALC-03), as listed. */
export type CustomBasisSummary = {
  id: string
  name: string
  description: string
  elements: string[]
  created_at: string
  calculation_count: number
}

/** D94: one element's definition; an element has several when its atoms differed. */
export type BasisVariant = {
  header: string
  contraction: string
  shells: { kind: string; scale: string; primitives: string[][] }[]
  ecp: {
    core_electrons: number | null
    max_angular: number
    blocks: { title: string; terms: string[][] }[]
  } | null
  /** The element's lines in Gaussian Gen/GenECP input. */
  text: string[]
}

export type CustomBasisDetail = Omit<CustomBasisSummary, 'elements' | 'calculation_count'> & {
  elements: { element: string; variants: BasisVariant[] }[]
  calculations: { id: string; type: string; node_id: string; node_label: string; geometry_level_only: boolean }[]
}

export type SourceFile = {
  id: string
  stored_path: string
  original_name: string
  origin_device: string
  origin_path: string
  checksum: string
  size: number
  imported_at: string
  exists: boolean
  /** D315c: where the output was before the archive took it; null when not archived. */
  archived_from?: ArchivedFrom | null
}

/** D315c: the old origin an archive record keeps ("Was: ..."). */
export type ArchivedFrom = {
  device: string
  path: string
  folder: string
  run_id: number
  at: string
  differs_from_import: boolean
}

/** D315: the Archive window's data (routes under /api/archive). */
export type ArchiveRun = {
  id: number
  server_id: string
  location: string
  mounted: boolean
  created_at: string
  state: string
  script_path: string
  command: string
  report_path: string | null
  jobs: number
  files: number
  from_this_computer: number
  applied_outputs: number
  /** D316: the labels of the levels of theory the run was narrowed to (none: everything). */
  levels: string[]
}
export type ArchiveState = {
  locations: Record<string, string>
  runs: ArchiveRun[]
  archived_outputs: number
}
export type ArchiveJob = {
  key: string
  kind: string
  folder: string
  node_id: string | null
  outputs: { source_file_id: string; name: string; origin: string; size: number | null }[]
  files: { name: string; source: string; size: number | null; why: string }[]
  choices: { source: string; name: string; size: number | null }[]
  warnings: string[]
  skipped: string | null
}
export type ArchivePlan = {
  server_id: string
  location: string
  mounted: boolean
  top: string
  counts: {
    jobs: number
    files: number
    bytes: number
    from_this_computer: number
    jobs_skipped: number
    outputs_skipped: number
    outside_levels: number
  }
  /** D316: every level of theory with the jobs ticking it would keep. */
  levels: { key: string; label: string; jobs: number }[]
  chosen_levels: { key: string; label: string }[]
  jobs: ArchiveJob[]
  skipped: { source_file_id: string; origin: string; reason: string }[]
  warnings: string[]
}
export type ArchivePlanIn = {
  server_id: string
  location?: string
  include: string[]
  exclude: string[]
  levels?: string[]
}
export type ArchiveWritten = ArchiveRun & { plan: ArchivePlan['counts']; next: string[] }
export type ArchiveSent = {
  sent: string[]
  there: string[]
  refused: { path: string; why: string }[]
  note: string
}
export type ArchiveChecked = { folder: string; state: string; why: string; flagged: string[] }
export type ArchiveReport = {
  run_id: number
  report_path: string
  statuses: Record<string, number>
  counts: { ready: number; skipped: number; applied: number; flagged: number }
  jobs: ArchiveChecked[]
}
export type ArchiveApplied = {
  run_id: number
  report_path: string
  entry_id: number | null
  counts: ArchiveReport['counts']
  applied: ArchiveChecked[]
  skipped: ArchiveChecked[]
  already: string[]
  note: string
}
export type ArchiveUndo = {
  entry_id: number
  files: { id: string; name: string; now: string; back_to: string }[]
  blockers: string[]
  undo_entry_id?: number
}

export type CalculationResult = {
  energy: number | null
  zpe: number | null
  e_corr: number | null
  h_corr: number | null
  g_corr: number | null
  e_zpe: number | null
  e_thermal: number | null
  h: number | null
  g: number | null
  temperature: number | null
  pressure: number | null
  molecular_mass: number | null
  symmetry_number: number | null
  point_group: string | null
  rotational_temperatures: number[] | null
  frequencies: number[]
  imaginary_count: number | null
  optimization_converged: boolean | null
  geometry_count: number
  printed: Record<string, string>
  /** D242: a TS guess's check of its saddle, a Hessian over the reacting region only (no ZPE or G). */
  mode_check?: SavedModeCheck | null
}

export type SavedModeCheck = {
  level: string | null
  imaginary: number[]
  lowest: number[]
  region: number[]
  partial: boolean
  on_reacting: boolean | null
  has_mode: boolean
}

export type Calculation = {
  id: string
  node_id: string
  type: CalculationType
  program: string
  program_version: string
  level: Level | null
  geometry_level: Level | null
  /** D255: the calculation a single point or frequency job is at, when it is linked to one. */
  geometry_source_id?: string | null
  composite_label: string
  parsed_level: Record<string, unknown> | null
  level_edited: boolean
  route: string
  title: string
  step_index: number | null
  step_count: number | null
  termination: 'normal' | 'abnormal' | 'unknown'
  charge: number | null
  multiplicity: number | null
  parse_warnings: string[]
  /** D168: a later free optimization on the node started where this one ended (absent in a
   * read-only copy made before it). */
  pre_optimization?: boolean
  /** D308: the node's geometry is shown from this calculation, and whether another's final
   * structure (same atoms) can be made the node's geometry (absent in a read-only copy). */
  node_geometry?: boolean
  can_be_node_geometry?: boolean
  /** D319: "+" or "-" when this is the relaxation of a TS's mode-follow end (absent in a
   * read-only copy made before it). */
  mode_follow_end?: '+' | '-' | null
  warnings: Finding[]
  source_file: SourceFile | null
  result: CalculationResult | null
  quasi_harmonic: QuasiHarmonic | null
  /** D162: the ⟨S²⟩ printed (absent in a read-only copy made before it). */
  spin?: Spin | null
  /** D163: the printed G's model and the frequency scale factor (absent in a read-only copy
   * made before it; null for a calculation without frequencies). */
  thermo?: ThermoModel | null
  notes: string
  /** D117: scan points left out of a scan path. */
  removed_points: number[]
  created_at: string
  /** D157: what held the structure while it was optimized ("constrained B(1,2)", "2 frozen atoms") */
  constraints?: string[]
  /** D262: where a merge brought it from */
  merged_from?: MergedFrom | null
  /** D262c: its file numbers the atoms otherwise; frames are read through the stored map */
  renumbered?: boolean
  /** D262d: the composite levels at which a merge set it aside: shown, not counted */
  set_aside?: string[]
}

/** D262h: a calculation's merge: the node it came from and when (naive UTC ISO). */
export type MergedFrom = { node_id: string; label: string; at: string; entry_id: number }

/** D162: the spin expectation value a calculation printed (Gaussian's before annihilation,
 * with `after` the value after it), S(S+1) of its multiplicity, and whether it is further from
 * it than 10 % (a singlet: above 0.1), which is W-SPIN. */
export type ThermoModel = {
  program: string
  /** RRHO (Gaussian), qRRHO (ORCA, Grimme's entropy), mRRHO (xTB); null for another program. */
  model: string | null
  model_text: string | null
  /** The scale factor the program's own thermochemistry used (1 when the file names none). */
  scale: number
  /** The printed frequencies already carry it (ORCA), so G_qh is computed from them scaled. */
  frequencies_scaled: boolean
  qh_scale: number
}

/** D163: a scale factor as few decimals as it needs: 0.97, 1. */
export function scaleText(scale: number): string {
  return String(Number(scale.toFixed(4)))
}

/** D163: what "G" is at a level or in a profile, from the printed G's models there ("Gaussian's
 * RRHO"): the badge text (the models alone) and its tooltip; null when there is none. */
export function gModelBadge(models: string[] | undefined): { text: string; title: string } | null {
  if (!models || models.length === 0) return null
  const short = models.map((m) => m.split("'s ").pop() ?? m)
  const mixed = models.length > 1
  return {
    text: mixed ? `${short.join(' + ')} ⚠` : short[0],
    title:
      `G is each frequency job's printed G: ${models.join(', ')}. ` +
      'Gaussian prints pure RRHO, ORCA Grimme\'s quasi-RRHO entropy, xTB its modified RRHO' +
      (mixed ? '; this level mixes them (W-G-MODEL).' : '.') +
      ' G_qh is computed the same way for every program.',
  }
}

/** D162: the spin expectation value a calculation printed (Gaussian's before annihilation,
 * with `after` the value after it), S(S+1) of its multiplicity, and whether it is further from
 * it than 10 % (a singlet: above 0.1), which is W-SPIN. */
export type Spin = {
  s2: number
  after: number | null
  ideal: number | null
  multiplicity: number | null
  contaminated: boolean
}

/** FR-EN-04: the G_qh correction recomputed from a frequency step, next to the printed one. */
export type QuasiHarmonic = {
  temperature: number
  cutoff: number
  correction: number | null
  code: string | null
  message: string | null
  raised_modes: number | null
  imaginary_excluded: number | null
}

export type EnergyType = 'E' | 'H' | 'G' | 'G_qh'

/** D83: a saved selectivity. Members are node ids (one TS) or group ids (all members). */
export type SelectivityOutcome = { id?: string; name: string; members: string[]; experimental: number | null }

export type Selectivity = {
  id: string
  name: string
  /** A composite level key, or null until one is chosen. */
  level: string | null
  energy_type: EnergyType
  /** K; null follows the G_qh temperature setting. */
  temperature: number | null
  conformers: 'boltzmann' | 'lowest'
  excess: 'ee' | 'de' | 'none'
  /** D103: a node or group; each TS is then balanced by the free species from it (D72). */
  reference_id: string | null
  notes: string
  outcomes: SelectivityOutcome[]
}

export type SelectivityFields = Partial<Omit<Selectivity, 'id'>>

export type SelectivityMemberResult = {
  node_id: string
  label: string
  group_id: string | null
  group_label: string | null
  role: Role
  /** Absolute, hartree. */
  value: number | null
  /** From the lowest TS of all outcomes, hartree. */
  relative: number | null
  /** Percent of all TSs, and of this outcome's. */
  share: number | null
  share_in_outcome: number | null
  /** D103: the free species balancing this TS from the reference, and their energy. */
  species: SpeciesCount[]
  species_value: number | null
  message: string | null
  /** D154: what the frequency job at the level says against this TS, if anything. */
  check?: EnergyCheck | null
}

export type SelectivityOutcomeResult = {
  id: string
  name: string
  experimental: number | null
  members: SelectivityMemberResult[]
  /** ΔΔG‡ in hartree from the lowest outcome, and the predicted percentage, both ways (S2). */
  boltzmann_ddg: number | null
  boltzmann_percent: number | null
  lowest_ddg: number | null
  lowest_percent: number | null
  experimental_percent: number | null
  experimental_ddg: number | null
}

export type Excess = { value: number; major: string } | null

export type SelectivityResult = {
  status: 'ok' | 'n/a' | 'refused' | 'incomplete'
  message: string | null
  level: string | null
  level_label: string | null
  energy_type: EnergyType
  temperature: number
  temperature_from_settings: boolean
  cutoff: number
  standard_state: StandardState
  /** D160: the temperatures of the frequency jobs H and G are read from. */
  job_temperatures?: number[]
  conformers: 'boltzmann' | 'lowest'
  reference_id: string | null
  reference_label: string | null
  outcomes: SelectivityOutcomeResult[]
  excess: { label: 'ee' | 'de'; boltzmann: Excess; lowest: Excess; experimental: Excess } | null
  notes: string[]
}

/** D171: a saved conformer equilibrium: populations of conformers, the rates of the TSs
 * between them and the time the set takes to reach equilibrium. */
export type EquilibriumMember = {
  /** A node or group; TS nodes are the barriers, a group counts with its members. */
  id: string
  /** The number of equivalent structures it stands for (D171d). */
  count: number
}

export type Equilibrium = {
  id: string
  name: string
  members: EquilibriumMember[]
  level: string | null
  energy_type: EnergyType
  /** K; null follows the G_qh temperature setting. */
  temperature: number | null
  /** The conformer the populations start from over time; null: the slowest start. */
  start_id: string | null
  /** D173: TS nodes and groups of the step that follows, for the Curtin–Hammett check. */
  next_ids: string[]
  notes: string
}

export type EquilibriumFields = Partial<Omit<Equilibrium, 'id'>>

export type EquilibriumConformer = {
  id: string
  label: string
  count: number
  /** Hartree; `relative` from the lowest conformer. */
  value: number
  relative: number
  /** Percent of all conformers. */
  population: number
  /** Index into `sets`. */
  set: number
  /** D171g: the highest point on the lowest way from `barrier_from_id`, hartree. */
  effective_barrier: number | null
  barrier_from_id: string | null
}

export type EquilibriumDirection = {
  from_id: string
  to_id: string
  /** Hartree; rate in 1/s, half-life in s (null when it is out of a number's range). */
  barrier: number
  rate: number
  half_life: number | null
}

export type EquilibriumBarrier = {
  id: string
  label: string
  count: number
  value: number
  relative: number
  /** The conformers it joins (two), or those it has edges to when it joins none. */
  joins: string[]
  directions: EquilibriumDirection[]
}

export type EquilibriumSet = {
  conformer_ids: string[]
  start_id: string | null
  start_chosen: boolean
  /** Seconds, fastest first; `slowest` is the largest. */
  relaxation_times: number[]
  unresolved: number
  slowest: number | null
  /** Seconds until every population is within 1 percentage point of equilibrium. */
  equilibrium_time: number | null
  /** Times in s; populations (0–1, within the set) per conformer, in `conformer_ids` order. */
  curve: { times: number[]; populations: number[][] } | null
}

export type EquilibriumNextMember = {
  id: string
  label: string
  /** Hartree, with its free species; `barrier` from the lowest conformer. */
  value: number | null
  species: { species_id: string; label: string; count: number }[]
  barrier: number | null
  /** Why it is left out. */
  message: string | null
}

/** D173: the next step from the pool of the lowest conformer's set (Curtin–Hammett). */
export type EquilibriumNextStep = {
  members: EquilibriumNextMember[]
  /** Hartree; G of the pool from the lowest conformer. */
  pool: number | null
  effective_barrier: number | null
  /** 1/s, and its time 1/rate in s. */
  rate: number | null
  time: number | null
  /** The slowest relaxation time of the pool, s, and its highest effective barrier. */
  interconversion_time: number | null
  interconversion_barrier: number | null
  /** time / interconversion_time, and RT ln of it (hartree). */
  ratio: number | null
  ddg: number | null
  faster: 'interconversion' | 'next step' | null
  message: string | null
  notes: string[]
}

export type EquilibriumResult = {
  status: 'ok' | 'n/a' | 'refused' | 'incomplete'
  message: string | null
  level: string | null
  level_label: string | null
  energy_type: EnergyType
  temperature: number
  temperature_from_settings: boolean
  cutoff: number
  standard_state: StandardState
  job_temperatures?: number[]
  unit: string
  lowest_id: string | null
  start_id: string | null
  conformers: EquilibriumConformer[]
  barriers: EquilibriumBarrier[]
  sets: EquilibriumSet[]
  next_step: EquilibriumNextStep | null
  notes: string[]
}

/** D86: a saved turnover, the TOF of one closed cycle (A13) from the energetic-span model. */
export type Turnover = {
  id: string
  name: string
  /** Node and group ids; the last returns to an earlier one. Empty until one is chosen. */
  path: string[]
  level: string | null
  energy_type: EnergyType
  /** K; null follows the G_qh temperature setting. */
  temperature: number | null
  compare_id: string | null
  notes: string
}

export type TurnoverFields = Partial<Omit<Turnover, 'id'>>

export type TurnoverPoint = {
  id: string
  label: string
  kind: 'node' | 'group'
  is_ts: boolean
  /** From the cycle's first node, balanced by the free species, hartree. */
  relative: number | null
  /** Degree of TOF control, 0 to 1. */
  control: number | null
}

export type TurnoverResult = {
  status: 'ok' | 'n/a' | 'refused' | 'incomplete'
  message: string | null
  level: string | null
  level_label: string | null
  energy_type: EnergyType
  temperature: number
  temperature_from_settings: boolean
  cutoff: number
  standard_state: StandardState
  /** D160: the temperatures of the frequency jobs H and G are read from. */
  job_temperatures?: number[]
  unit: string
  cycle: string[]
  points: TurnoverPoint[]
  /** ΔG_r and δE in hartree; TOF in 1/s. */
  reaction: number | null
  tof: number | null
  tof_span: number | null
  span: number | null
  /** Indices into points. */
  tdts: number | null
  tdi: number | null
  profile: Profiles | null
  table: EnergyTable | null
  comparison: {
    id: string
    name: string
    tof: number | null
    ratio: number | null
    percent: number | null
    ddg: number | null
    message: string | null
  } | null
  notes: string[]
}

/** FR-EN-01: a composite level and the energy types that have at least one value there. */
export type EnergyOptions = {
  /** D161: `bsse` when a node has a counterpoise job's BSSE at the level. D160: `job_temperatures`,
   * those of the frequency jobs H and G at the level are read at. D163: `g_models`, the printed
   * G's models at the level ("Gaussian's RRHO"). */
  levels: {
    key: string
    label: string
    types: EnergyType[]
    bsse?: boolean
    job_temperatures?: number[]
    g_models?: string[]
  }[]
  temperature: number
  cutoff: number
  standard_state: StandardState
}

/** One node's or group's energy in hartree, or null with the reason (EN-3: no fallback). */
export type EnergyValue = {
  value: number | null
  code: string | null
  message: string | null
  energy_calculation_id: string | null
  thermo_calculation_id: string | null
  details: Record<string, unknown>
  /** D154: what the frequency job at the geometry level says against the node's role. */
  check?: EnergyCheck | null
  /** D250: the frequency job `check` judged the value by, for E too; null when none. */
  check_calculation_id?: string | null
}

/** D154: a transition state without exactly one imaginary frequency (or without a frequency
 * job), or a minimum with one, at the level shown; D158: also a frequency job not at a
 * stationary point (W-FREQ-NONSTAT), an unfinished optimization (W-OPT-INC) or a calculation
 * that ended abnormally (W-TERM). `code` and `message` are the first issue and every message
 * joined; `issues` lists each. Never changes the value or a status (D19). */
export type EnergyCheck = { code: string; message: string; issues?: { code: string; message: string }[] }

/** D160: W-TEMP (H or G values read at different temperatures, or at one other than G_qh's) and
 * W-STDSTATE (free species joining or leaving at 1 atm in a solvation model). */
export type EnergyNote = { code: string; message: string }

export type EnergyView = {
  level: string
  type: EnergyType
  /** D161: each node's counterpoise BSSE at the level was added ("With BSSE"). */
  bsse?: boolean
  values: Record<string, EnergyValue>
  /** D249: `check`, what the calculations of the free species joining or leaving there say. */
  edges: Record<string, { delta: number | null; direct: boolean; message?: string | null; check?: string | null }>
  reference_id: string | null
  /** ΔX of each node and group from the reference, with the species that balance it (D72). */
  relative: Record<
    string,
    {
      value: number | null
      species: SpeciesCount[]
      message: string | null
      joined: boolean
      /** D249: what the calculations of the free species balancing it say. */
      check?: string | null
    }
  >
  notes?: EnergyNote[]
  /** D197: by group id, for the groups that show their members' populations. */
  populations?: Record<string, GroupPopulation>
}

/** D197: a group's members' Boltzmann shares at the view's level and type. */
export type GroupPopulation = {
  status: 'ok' | 'incomplete' | 'refused'
  message: string | null
  /** Transition states share the flux over them, not a population. */
  kind: 'conformers' | 'transition_states'
  type: EnergyType
  temperature: number
  counted: number
  total: number
  /** Percent of the members counted; null with why for one not counted. */
  members: Record<string, { percent: number | null; message: string | null }>
  notes: string[]
}

export type PathChoice = {
  transition_id: string
  node_id: string
  label: string
  status: string
  /** D108: a node or a group; a node's group, when it is in one. */
  kind?: 'node' | 'group'
  group_label?: string | null
  /** D228: its transition is drawn the other way; the pathway would follow it backwards. */
  against?: boolean
}
/** `choices`: the ways on from the last node; D228 `before`: the ways in to the first. */
export type Pathway = {
  path: string[]
  choices: PathChoice[]
  closed: boolean
  before?: PathChoice[]
  /** D344: the transition between each pair of neighbours of `path`. */
  transitions?: string[]
}
/** D228: what one step of a pathway can be swapped for, with the pathway the swap gives. */
export type PathAlternative = {
  node_id: string
  label: string
  kind: 'node' | 'group'
  group_label?: string | null
  path: string[]
}

/** D314 (d): where a node or group fits on one pathway: the ids to add after its last step
 * (the node last) and before its first (the node first), each null where it does not fit, and
 * `why` when it fits neither way. */
export type PathPlacement = { after: string[] | null; before: string[] | null; why: string | null }

/** D190: a pathway of a saved energy profile; `shown` draws it on the figure. */
/** D194: the step at index `at` of a pathway, and every step after it, moved `by` columns later. */
export type PathShift = { at: number; by: number }
export type ProfilePath = {
  ids: string[]
  branch_id: string | null
  shown: boolean
  shifts?: PathShift[]
  /** D195: the colour the user chose ("#rrggbb"); null: the branch's colour. */
  colour?: string | null
}
/** D190: a saved energy profile, a named figure of pathways the drawer opens. */
export type EnergyProfile = {
  id: string
  name: string
  paths: ProfilePath[]
  /** D221: its pathways through a node deleted since, as stored; listed in the drawer, never
   * drawn. Absent from profiles read before D221. */
  lost?: ProfilePath[]
  /** D205: the node or group all its pathways are relative to; null: the first node shown. */
  reference_id?: string | null
}

export type ProfilePoint = EnergyValue & {
  id: string
  kind: 'node' | 'group'
  label: string
  is_ts: boolean
  step_id: string | null
  step_name: string | null
  step_position: number | null
  branch_id: string | null
  relative: number | null
  /** D69: free species added (count > 0) or subtracted (count < 0) to balance this point. */
  species: SpeciesCount[]
  species_message: string | null
  /** D221, W-COMPARE: how its atoms or charge, with its free species, differ from the
   * reference's ("C2H4 more"); `relative` is then null. Absent from copies made before D221. */
  mismatch?: string | null
  /** D181: a TS point's ΔX‡ of its step in hartree (D177), and the index of the point on the
   * pathway it is measured from; absent from copies made before D181. */
  step_barrier?: number | null
  step_barrier_from?: number | null
}

export type Profiles = {
  level: string
  level_label: string
  type: EnergyType
  /** D161: each node's counterpoise BSSE at the level was added. */
  bsse?: boolean
  reference_id: string
  reference_value: number | null
  temperature: number
  cutoff: number
  standard_state: StandardState
  /** D160: the temperatures of the frequency jobs H and G are read from, and the view's notes. */
  job_temperatures?: number[]
  notes?: EnergyNote[]
  /** D163: the printed G's models behind the points ("Gaussian's RRHO"). */
  g_models?: string[]
  profiles: {
    points: ProfilePoint[]
    segments: { transition_id: string; forward: boolean; status: string; direct: boolean }[]
  }[]
  /** A247: one answer per candidate asked for, in their order. */
  candidates?: { points?: ProfilePoint[]; error?: string }[]
}

export type ProfileRequest = {
  paths: string[][]
  reference_id: string | null
  level: string
  type: EnergyType
  unit?: string
  /** D161: add each node's counterpoise BSSE at the level (off by default). */
  bsse?: boolean
  /** A247: pathways with one way added, each valued as the profile would be after that click. */
  candidates?: ProfileCandidate[]
}

export type ProfileCandidate = {
  path: string[]
  /** The place in `paths` of the pathway it grows; null when that one is not drawn. */
  replaces: number | null
  /** The end the way was added at, from which the pathway is walked on as the click walks it. */
  follow: 'after' | 'before'
  branch_id: string | null
}

/** D177: beside a table row, its point, branch, role and a TS row's ΔX‡ of the step (not in the CSV). */
export type EnergyTableRow = { id: string; branch_id: string | null; is_ts: boolean; barrier: string | null }

export type EnergyTable = { columns: string[]; rows: string[][]; points?: EnergyTableRow[]; notes?: EnergyNote[] }

export type StepPlan = {
  index: number
  type: CalculationType
  title: string | null
  route: string | null
  level_label: string
  geometry_level_label: string | null
  termination: string
  optimization_converged: boolean | null
  energy: number | null
  charge: number | null
  multiplicity: number | null
  atom_count: number
  geometry_count: number
  frequency_count: number
  imaginary_count: number | null
  lowest_frequencies: number[]
  thermo: Record<string, number | string>
  rmsd_to_node: number | null
  assignment: 'node' | 'derived' | 'preview'
  missing: string[]
}

export type NameRequest = {
  kind: 'basis' | 'dispersion'
  key: string
  description: string
  elements: string[]
  title: string | null
  name: string | null
  recognised: boolean
}

/** What an import would write; nothing is stored until it is committed (FR-IMP-05). */
export type ImportPlan = {
  token: string
  program: string
  program_version: string | null
  original_name: string
  size: number
  checksum: string
  mode: 'new' | 'planned' | 'onto'
  target_node_id: string | null
  target_label: string | null
  chosen_step: number | null
  steps: StepPlan[]
  xyz: string | null
  derived_offered: boolean
  duplicates: { node_id: string; label: string; rmsd: number }[]
  already_imported: { original_name: string; imported_at: string; nodes: string[] }[]
  names: NameRequest[]
  warnings: Finding[]
  suggested: { label: string; role: Role; status: Status }
  origin: { device: string; path: string; name: string }
  blockers: string[]
  /** 'ensemble' for a CREST conformer ensemble (FR-IMP-10), which has no job steps. */
  kind: 'steps' | 'ensemble' | 'irc'
  ensemble: EnsemblePlan | null
  /** D134: an IRC file planned as an ordinary import: the TS nodes it starts from, nearest first. */
  irc_targets?: { node_id: string; label: string; rmsd: number }[] | null
  /** D131: the IRC part an IRC import adds ('both' directions for a path that has two). */
  irc?: { part: 'path' | 'end'; direction: IrcDirection | 'both' | null } | null
  /** D268, A192: the file is an IRC end's optimization, planned into its TS's IRC. */
  irc_end?: { node_id: string; label: string; direction: IrcDirection; reason: string } | null
  /** D246: an optimization at a level the node lacks that can be added beside the node's
   * geometry; without it, it continues the node's optimization or goes to a derived node. */
  beside?: BesidePlan | null
  /** D260: the file's optimization can replace the node's geometry at its level */
  replace?: ReplacePlan | null
}

export type BesidePlan = {
  step: number
  level_label: string
  default: boolean
  chosen: boolean
  alternative: 'continue' | 'derived'
}

/** D260: what replacing the node's geometry at a level removes, and what blocks it. */
export type ReplacePlan = {
  step: number
  level_label: string
  calculation_ids: string[]
  removes: RemovedCalculation[]
  files: string[]
  node_geometry: boolean
  blockers: string[]
  chosen: boolean
}

/** D259: a calculation to remove, with those sitting on it and the files that go with them. */
export type RemovedCalculation = { id: string; type: string; level: string | null; file: string | null; step: number | null }
export type CalculationRemoval = {
  node_id: string
  node_label: string
  calculation: RemovedCalculation
  linked: RemovedCalculation[]
  files: string[]
  /** D286: the import of a calculation that goes gave the node its coordinates; these go back */
  earlier_coordinates: { file: string | null; atoms: number } | null
}

/** D262: what merging one node into another would do (the preview), or did. */
export type MergeOptions = {
  /** Atom pairs fixed by hand, 1-based [kept node's atom, merged node's atom] */
  pairs?: [number, number][]
  /** On two different branches: none (shared by both, D67), keep the kept node's, take the other's */
  branch?: 'none' | 'keep' | 'take'
  anyway?: boolean
}

export type MergeNode = { id: string; label: string; kind: string; role: string }

export type MergeLevel = {
  key: string
  label: string
  energy_type: string
  /** hartree */
  into_value: number | null
  from_value: number | null
  /** whose calculations count at the level */
  counts: 'into' | 'from'
}

export type MergeCalculation = RemovedCalculation & { irc_part: string | null; set_aside: string[] }

export type MergePreview = {
  into: MergeNode
  from: MergeNode
  refusals: string[]
  warnings: string[]
  match:
    | (Omit<AtomMatch, 'start_id' | 'end_id' | 'start_xyz' | 'end_xyz' | 'renumbered_xyz'> & {
        real_formed: [number, number][]
        real_broken: [number, number][]
      })
    | null
  /** RMSDs after fitting: the whole match first (level null), then one per shared geometry level */
  geometries: { level: string | null; rmsd: number | null; warned: boolean }[]
  levels: MergeLevel[]
  /** the geometry the kept node shows afterwards, and whose */
  card: { from: 'into' | 'from'; level: string | null } | null
  calculations: MergeCalculation[]
  set_aside_on_into: MergeCalculation[]
  edges_moved: string[]
  edges_dropped: string[]
  changes: string[]
  branch: 'none' | 'keep' | 'take'
  /** the two are on two different branches, so the branch choice applies */
  branch_choice: boolean
  can_merge: boolean
  entry_id?: number
}

/** D246: one of the optimized geometries a node holds. */
export type NodeGeometry = {
  calculation_id: string
  level_label: string | null
  node_geometry: boolean
  pre_optimization: boolean
}

export type EnsembleConformer = {
  /** Position in the file, 1-based. */
  index: number
  energy: number
  /** Hartree above the lowest conformer. */
  relative: number
  selected: boolean
}

export type EnsemblePlan = {
  count: number
  method: string
  level_label: string
  charge: number | null
  multiplicity: number | null
  atom_count: number
  selected_count: number
  conformers: EnsembleConformer[]
}

export type ImportOptions = {
  target_node_id?: string | null
  step?: number | null
  duplicate_action?: 'attach' | 'new' | null
  duplicate_node_id?: string | null
  create_derived?: boolean
  /** D246: add the optimization beside the node's geometry; unset takes the plan's default. */
  beside?: boolean | null
  /** D260: replace the node's geometry at the file's level instead of a derived node */
  replace?: boolean
  basis_names?: Record<string, string>
  dispersion_names?: Record<string, string>
  label?: string | null
  kind?: NodeKind | null
  role?: Role | null
  status?: Status | null
  origin_device?: string | null
  origin_path?: string | null
  original_name?: string | null
  pos_x?: number | null
  pos_y?: number | null
  conformer_count?: number | null
  conformers?: number[] | null
  method?: string | null
  charge?: number | null
  multiplicity?: number | null
  /** D131: import the file as part of the target TS node's IRC: its path, or a job run on one
   * of its end points ('forward' or 'reverse'). */
  irc_part?: 'path' | 'end' | null
  irc_direction?: IrcDirection | null
  /** D268: false imports an IRC end's optimization as a node of its own, not into its TS's IRC. */
  irc_end?: boolean | null
  /** D137: a scan path (a joined scan) shown on this edge, its box on the canvas or not. */
  path_edge_id?: string | null
  on_edge_only?: boolean
  /** D193: the canvas a new node goes on (the one open); null for the main canvas. */
  canvas_id?: string | null
}

export type ImportResult = {
  node_id: string | null
  derived_node_id: string | null
  calculation_ids: string[]
  group_id: string | null
}

/** D97: where a file of a batch goes: an existing node, the node another file of the batch
 * makes, or a new node or group. */
export type BatchTarget = {
  kind: 'node' | 'file' | 'new' | 'group'
  node_id: string | null
  file_id: string | null
  label: string
  file?: string
}

export type BatchRow = {
  id: string
  path: string
  name: string
  program: string
  version: string | null
  size: number
  kind: 'steps' | 'ensemble' | 'irc'
  included: boolean
  skipped: 'imported_before' | 'same_file' | null
  skipped_detail: string | null
  order: number | null
  match: 'geometry' | 'first_geometry' | 'name' | 'name_close' | 'new' | 'chosen' | 'duplicate' | 'none' | 'irc' | 'irc_end'
  target: BatchTarget | null
  mode: 'new' | 'planned' | 'onto' | null
  derived: boolean
  candidates: { node_id: string; label: string }[]
  duplicates: (BatchTarget & { rmsd: number })[]
  duplicate_action: 'attach' | 'new' | null
  label: string | null
  jobs: string
  level_label: string | null
  termination: 'normal' | 'abnormal'
  atom_count: number
  steps: Pick<
    StepPlan,
    'index' | 'type' | 'level_label' | 'geometry_level_label' | 'termination' | 'optimization_converged' | 'energy' | 'assignment'
  >[]
  warnings: Finding[]
  blockers: string[]
  /** D104: a step's method needs a basis set the file never names (ChkBasis) */
  basis_missing: boolean
  /** the basis set it gets at import instead */
  basis_given: string | null
}

/** D97, FR-IMP-14: the proposed import of a whole folder; nothing is stored until Import. */
export type BatchPlan = {
  token: string
  folder: string
  recursive: boolean
  suffixes: string[]
  origin_device: string
  rows: BatchRow[]
  other_count: number
  unreadable: { path: string; reason: string }[]
  names: NameRequest[]
  blockers: string[]
  counts: {
    files: number
    included: number
    new: number
    attached: number
    finished: number
    skipped: number
    basis_missing: number
  }
  /** D104: the basis set given for every file that names none */
  missing_basis: string
}

export type BatchRowChoice = {
  included?: boolean | null
  /** "auto", "new", "node:<id>" or "file:<file id>" */
  target?: string | null
  duplicate_action?: 'attach' | 'new' | null
  label?: string | null
  /** D104: this file's basis set if it names none; overrides the batch's */
  basis?: string | null
}

export type BatchOptions = {
  rows?: Record<string, BatchRowChoice>
  basis_names?: Record<string, string>
  dispersion_names?: Record<string, string>
  /** D104: the basis set for every file that names none */
  missing_basis?: string | null
  origin_device?: string | null
  suffixes?: string[] | null
  /** D193: the canvas new nodes go on (the one open); null for the main canvas. */
  canvas_id?: string | null
}

export type BatchImported = {
  imported: number
  files: { file: string; how: string; node_id: string | null; group_id: string | null; label: string; calculations: number }[]
}

/** FR-OV-01: the resume overview. */
export type BranchSummary = {
  id: string | null
  name: string
  colour: string | null
  status: Status | null
  counts: Partial<Record<Status, number>>
  node_count: number
}

export type OpenItem = {
  kind: 'node' | 'transition' | 'group'
  id: string
  label: string
  reason: 'failed' | 'running_externally' | 'planned' | 'warning' | 'direct'
  detail: string
  branch_ids: string[]
}

export type Overview = {
  branches: BranchSummary[]
  open_items: OpenItem[]
  recent: HistoryEntry[]
  steps: { id: string; name: string; position: number; notes: string }[]
  group_count: number
}

export type FolderListing = {
  path: string
  parent: string | null
  is_investigation: boolean
  entries: { name: string; path: string; is_investigation: boolean; is_file: boolean; size: number | null }[]
  roots: string[]
}

export type XyzLineError = { line: number; message: string }

/** The first three problems of a refusal, and how many more there are. */
function firstThree(problems: string[]): string {
  const more = problems.length - 3
  return problems.slice(0, 3).join('; ') + (more > 0 ? `; and ${more} more` : '')
}

function errorMessage(status: number, detail: unknown): string {
  if (typeof detail === 'string') return detail
  // FastAPI's validation errors: where each one is (`loc`) and what is wrong (`msg`).
  if (Array.isArray(detail) && detail.length > 0) {
    return firstThree(
      (detail as { loc?: unknown[]; msg?: string }[]).map(({ loc, msg }) => {
        const field = loc?.findLast((part) => typeof part === 'string' && !['body', 'query', 'path'].includes(part))
        return field ? `${field}: ${msg}` : String(msg)
      }),
    )
  }
  const found = detail as { message?: unknown; xyz_errors?: XyzLineError[] } | null | undefined
  if (typeof found?.message === 'string') return found.message
  if (found?.xyz_errors?.length) {
    return firstThree(found.xyz_errors.map(({ line, message }) => `line ${line}: ${message}`))
  }
  if (status >= 500) {
    return (
      `Something went wrong inside Chembook3D (HTTP ${status}). The details are in the terminal ` +
      'it was started from, or in launcher.log if the launcher started it; reload the page to see ' +
      'what was saved.'
    )
  }
  return `Request failed (HTTP ${status})`
}

/** An error response from the backend, with its parsed `detail`. */
export class ApiError extends Error {
  status: number
  detail: unknown

  constructor(status: number, detail: unknown) {
    super(errorMessage(status, detail))
    this.status = status
    this.detail = detail
  }

  get xyzErrors(): XyzLineError[] | null {
    const detail = this.detail as { xyz_errors?: XyzLineError[] } | null
    return detail && Array.isArray(detail.xyz_errors) ? detail.xyz_errors : null
  }

  get blockers(): string[] | null {
    const detail = this.detail as { blockers?: string[] } | null
    return detail && Array.isArray(detail.blockers) ? detail.blockers : null
  }

  get lock(): { host?: string; opened_at?: string; can_force?: boolean } | null {
    const detail = this.detail as { locked?: { host?: string; opened_at?: string; can_force?: boolean } } | null
    return this.status === 409 && detail && detail.locked ? detail.locked : null
  }

  get syncConflict(): SyncConflict | null {
    const detail = this.detail as { sync_conflict?: SyncConflict } | null
    return this.status === 409 && detail && detail.sync_conflict ? detail.sync_conflict : null
  }

  get needsUpgrade(): { from: string; to: string } | null {
    const detail = this.detail as { needs_upgrade?: { from: string; to: string } } | null
    return this.status === 409 && detail && detail.needs_upgrade ? detail.needs_upgrade : null
  }
}

/** Whether the Claude panel can run here (D92). */
export type ClaudeStatus = {
  /** Claude Code was found on this computer. */
  available: boolean
  /** The panel may be used from this page (the app listens on 127.0.0.1 only). */
  enabled: boolean
  reason: string | null
  /** The chembook3d MCP server (D91) is part of this version of the app. */
  notebook_tools: boolean
  install: { command: string; docs: string }
}

/** D223: "Work on its own" for the open investigation. */
export type ClaudeAutonomy = {
  on: boolean
  /** Seconds: the longest local job Claude may start on its own. */
  job_limit: number
  /** What the dialog offers. */
  job_limits: number[]
  /** Claude may also start cloud sessions without asking. */
  cloud: boolean
  /** D272b: and submit Saga node jobs without the dialog, within the standing budget on Saga. */
  saga_jobs?: boolean
  since: string | null
  /** The copy of the database made when it was turned on (in backups/). */
  backup: string | null
  /** D272g: the Saga jobs of Claude's the app follows, while it is on. */
  saga?: SagaWatch | null
  /** D306f: one line on the latest use of a standing rule for Saga, in the last day. */
  rule_notice?: string | null
}

/** D306b: what a standing rule does with the running scan: stop and salvage it, or keep it running. */
/** D312e: a Saga job Stop all would stop. */
export type SagaPauseJob = {
  attempt: string
  job_id: string
  name: string
  investigation: string
  state: string
  submitted: string | null
  stopped: string | null
}
export type SagaPauseState = { paused: boolean | null; error: string | null; jobs: SagaPauseJob[] }
export type SagaStopAll = {
  paused: boolean
  pause_error: string | null
  jobs: (SagaPauseJob & { outcome: 'stopped' | 'failed'; detail: string })[]
}
/** D320c: who acts on an investigation's Saga jobs (times in UTC, ISO 8601). */
export type SagaLease = {
  name: string
  mine: boolean
  playground: string | null
  taken: string
  renewed: string
  released: string | null
  lapsed: boolean
}
/** D320b: a node's handover note, markdown; null until an attempt or the agent wrote one. */
export type NodeHandover = { node_id: string; note: string | null; agent_written: boolean }
export type SagaLeaseState = {
  computer: string
  lease: SagaLease | null
  handed_over: boolean
  playgrounds: SagaLease[]
  lapse_hours: number | null
  error: string | null
}
export type SagaTakeOver = {
  lease: SagaLease
  previous: SagaLease | null
  recovered: string[]
  skipped: { attempt: string; reason: string }[]
  error?: string
}
export type SagaRuleChoice = 'stop' | 'keep_running'

/** D306f: one use of a standing rule. */
export type SagaRuleUse = {
  use: number
  at: string
  state: 'reserved' | 'used'
  server_id: string
  attempt: string
  node_id?: string
  node_label?: string | null
  done?: string
  prepared?: string | null
  snapshot?: string
}

/** D306: a standing rule that approves a running Saga scan's top past a clear top. */
export type SagaRule = {
  id: string
  kind: 'scan_top_clear'
  choice: SagaRuleChoice
  created_at: string
  created_by: string
  expires_at: string
  uses_allowed: number
  uses: SagaRuleUse[]
  ended_at: string | null
  ended_by: string | null
  state: 'active' | 'ended' | 'expired' | 'used_up'
  uses_left: number
}

export type SagaRuleLimits = {
  choices: SagaRuleChoice[]
  default_choice: SagaRuleChoice
  default_hours: number
  max_hours: number
  default_uses: number
  max_uses: number
}

/** D272g: the app looks at each followed Saga job every 30 minutes while the login is live. */
export type SagaWatch = {
  following: number
  /** Of those, the ones whose wrapper log says they started. */
  running: number
  /** Servers with no login: the app waits for the person to log in again. */
  paused: string[]
  checked: string | null
  next_check: string | null
  /** D320c: why this computer does not follow them (another holds the lease, or handed over). */
  elsewhere?: string | null
  /** D272b: the jobs Claude submitted without the dialog, still followed, each with a Stop. */
  unattended?: SagaUnattended[]
  /** D272b: the standing budget as the app last read it from Saga. */
  budget?: {
    server: string
    read: string
    budget: SagaBudget | null
    /** D278: the job settings in force per kind of node job; none from a helper before it. */
    resources?: Record<string, { nodes: number; cores: number; hours: number }> | null
  } | null
}

export type SagaUnattended = {
  attempt: string
  server_id: string
  job_id: string
  kind: string
  name: string
  state: string
  submitted: string | null
  stopped: string | null
}

/** D272a-b: Chembook's own limit on unattended Saga node jobs, as the helper counts it. */
export type SagaBudget = {
  jobs: number
  core_hours: number
  renewed: string
  spent: number
  left: number
  in_flight: number
  allocation: number
  renew: string
}

/** D330: how many history entries are asked for at a time, and the most the backend sends. */
export const HISTORY_PAGE = 200
export const HISTORY_MOST = 5000

/** D91: this tab's name in the backend's change counter, so it reloads only for changes made
 * elsewhere (by Claude, or in another tab). */
export const CLIENT_ID = `tab-${Math.random().toString(36).slice(2, 10)}`

let investigationIdentity: string | null = null
let investigationGeneration = 0

/** Bind requests to the notebook this tab displays, including while another tab switches it. */
/** The folder of the investigation this tab shows. */
export const investigationFolder = () => investigationIdentity

export function setInvestigationIdentity(folder: string | null): void {
  investigationIdentity = folder
  investigationGeneration += 1
}

/** A queued notebook operation retains its initiating investigation even after its UI closes. */
export function captureInvestigation() {
  const generation = investigationGeneration
  return <T,>(operation: () => Promise<T>): Promise<T> => {
    if (generation !== investigationGeneration) {
      return Promise.reject(new ApiError(409, 'The investigation changed before this operation ran'))
    }
    return operation()
  }
}

// Mirrors live.IDENTITY_DISCOVERY: requests that open, close or switch the notebook (or only read
// the start page) carry no identity, and their answer stands even when the live link has shown the
// switch first. D235: making, discarding and Merge… of a playground switch it too, and so does
// making one its own investigation (D236). Mirrors live.IDENTITY_DISCOVERY.
const unscoped =
  /^\/(live|presence|investigation|health|folders|remote)(\?|$)|^\/investigations(?:\/open|\/clone)?$|^\/sync\/resolve$|^\/playgrounds(?:\/discard|\/merge\/start|\/detach)?$|^\/playgrounds\/(?:discard|detach)-preview\?/

/** Browser links and image loads cannot send our header; retain the rendered target in the URL. */
export function investigationUrl(path: string): string {
  return `${path}${path.includes('?') ? '&' : '?'}expected_investigation=${encodeURIComponent(investigationIdentity ?? '')}`
}

function notebookHeaders(path: string): Record<string, string> {
  return unscoped.test(path) ? {} : { 'X-Chembook-Investigation': encodeURIComponent(investigationIdentity ?? '') }
}

function checkResponseIdentity(path: string, generation: number): void {
  // Close captures its target in the header, but live can report its completion before a
  // slow push returns. Its sync outcome still belongs to that close operation.
  if (!unscoped.test(path) && path !== '/investigations/close' && generation !== investigationGeneration) {
    throw new ApiError(409, 'The investigation changed while this request was running')
  }
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const generation = investigationGeneration
  const raw = body instanceof Blob
  const headers: Record<string, string> = { 'X-Chembook-Client': CLIENT_ID, ...notebookHeaders(path) }
  if (body !== undefined) headers['Content-Type'] = raw ? 'application/octet-stream' : 'application/json'
  const response = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : raw ? body : JSON.stringify(body),
    signal,
  })
  checkResponseIdentity(path, generation)
  if (!response.ok) throw await apiError(response)
  if (response.status === 204) return undefined as T
  const result = (await response.json()) as T
  checkResponseIdentity(path, generation)
  return result
}

const inFlight = new Map<string, Promise<unknown>>()

/** One GET for callers that ask in the same tick (the node panel's three lists of one node's
 * calculations). The key holds the investigation's generation, so a caller after a switch
 * never gets the request of the one before. */
function shared<T>(path: string): Promise<T> {
  const key = `${investigationGeneration} ${path}`
  let found = inFlight.get(key) as Promise<T> | undefined
  if (!found) {
    found = request<T>('GET', path)
    inFlight.set(key, found)
    setTimeout(() => inFlight.delete(key), 0)
  }
  return found
}

/** GET a text file. A refusal throws an ApiError. */
async function requestText(path: string): Promise<string> {
  const generation = investigationGeneration
  const response = await fetch(`/api${path}`, { headers: { 'X-Chembook-Client': CLIENT_ID, ...notebookHeaders(path) } })
  checkResponseIdentity(path, generation)
  if (!response.ok) throw await apiError(response)
  return await response.text()
}

/** The backend's error as an ApiError, with its JSON `detail` when it sent one. */
async function apiError(response: Response): Promise<ApiError> {
  let detail: unknown = null
  try {
    detail = ((await response.json()) as { detail?: unknown }).detail
  } catch {
    // not JSON
  }
  return new ApiError(response.status, detail)
}

/** POST `body` as JSON for a file read as a blob. A refusal throws an ApiError, carrying the
 * backend's `detail` only with `withDetail` (the CSV exports show the bare HTTP status). */
async function requestBlob(path: string, body: unknown, withDetail = false): Promise<{ blob: Blob; headers: Headers }> {
  const generation = investigationGeneration
  const response = await fetch(`/api${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Chembook-Client': CLIENT_ID, ...notebookHeaders(path) },
    body: JSON.stringify(body),
  })
  checkResponseIdentity(path, generation)
  if (!response.ok) throw withDetail ? await apiError(response) : new ApiError(response.status, null)
  const blob = await response.blob()
  checkResponseIdentity(path, generation)
  return { blob, headers: response.headers }
}

/** D91: a delete Claude asks for; the app does it only on the user's Confirm. */
export type ClaudeRequest = {
  id: string
  action: string
  summary: string
  preview?: string | null
  reason: string
  status: 'pending' | 'running' | 'done' | 'refused' | 'expired' | 'failed'
  seconds_left: number
  /** The confirmed action's own answer; only what the dialog reads is typed. */
  result?: { stop_unconfirmed?: string } | null
  error: string | null
  /** D303d (Q133 c): named ways the user picks one of in the dialog; Claude may suggest one. */
  choices?: ClaudeRequestChoice[] | null
  suggested?: string | null
  choice?: string | null
}

export type ClaudeRequestChoice = { value: string; label: string; consequence: string }

/** D226: something Claude asks the open page to do, as the user would there. */
export type PageCommand = { id: string; action: string; params: Record<string, unknown> }

export type Live = {
  version: number
  /** Something was changed elsewhere since the version asked about. */
  changed: boolean
  confirm_version: number
  confirmations: ClaudeRequest[]
  commands: PageCommand[]
  /** D227: counts Claude's changes to the saved energy profiles. */
  profiles_version?: number
  investigation: string | null
}

/** What the tab shows, for Claude's get_selection (D91). */
export type SelectionReport = {
  nodes: string[]
  groups: string[]
  transitions: string[]
  branch_id: string | null
  view: string
  level: string | null
  energy_type: string | null
  reference_id: string | null
}

/** D105: what the notebook showed when last used, saved in the investigation (view only, not in
 * the history). The backend drops records deleted since. */
export type ViewState = {
  level: string | null
  energy_type: EnergyType | null
  reference_id: string | null
  edge_energies: boolean
  filters: { branches: string[]; statuses: string[]; steps: string[] }
  /** Expanded groups and (D193) sub-investigation boxes. */
  expanded: string[]
  /** D193: the sub-investigation whose canvas is open; null for the main canvas. */
  canvas?: string | null
  drawer: {
    open: boolean
    tab: 'profile' | 'table'
    /** D190: the saved energy profile the drawer has open. */
    profile_id: string | null
  }
}

/** D128: the view a read-only copy opens on, as the app showed it when the copy was made. */
export type SharedViewState = Omit<ViewState, 'reference_id' | 'drawer'> & {
  mode: 'compact' | 'energy' | 'structure' | null
  drawer: { open: boolean; tab: 'profile' | 'table' }
}

/** D107: what a tab's long poll on the backend's presence says. */
export type Presence = {
  /** Started by the launcher: the server stops when the last tab has closed. */
  launched: boolean
  stopping: boolean
  /** From the launcher: why the checkout was not updated, or the old interface is shown. */
  notices: string[]
  /** After Shut down: how the push of a synced investigation went. */
  sync: string | null
}

/** D107: what the Shut down question mentions. */
export type ShutdownInfo = { launched: boolean; investigation: boolean; linked: boolean; claude_panel: boolean }

/** A `claude --cloud` launch of a calculation job that waits for the user's answer (D93). */
export type LaunchQuestion = { job_id: string; name: string; screen: string }

/** D122: a saved SSH server such as Saga, and its connection held by the keeper. */
export type RemoteServer = {
  id: string
  name: string
  host: string
  port: number
  username: string
  connected: boolean
  /** When the login happened (seconds since 1970). */
  since: number | null
  /** The shell's current directory, when it reports it. */
  cwd: string | null
  tracked: boolean
  shell: 'running' | 'ended' | null
  /** Why the last connection ended, when it was not a log out. */
  lost: string | null
  /** D123a: the next shell forwards X11 windows to this display on this computer. */
  x11: boolean
  x11_display: string
  /** The display the running shell forwards to, and whether an X server answers there. */
  shell_x11: string | null
  x11_ready: boolean | null
  /** D123c: the shell has the `inspect FILE` command (and `scans FILE`, D138). */
  inspect: boolean
  /** D126: the user lets Claude write new files in the current directory in this login. */
  claude_writes: boolean
  /** What Claude wrote in this login, oldest first. */
  claude_written: WrittenFile[]
}

/** D126: a file Claude wrote on a server. */
export type WrittenFile = {
  path: string
  size: number
  /** Seconds since 1970. */
  time: number
  /** The original of an edited copy, unchanged. */
  based_on: string | null
  folders: string[]
}

export type RemoteStatus = { enabled: boolean; reason: string | null; servers: RemoteServer[] }

export type ServerFields = {
  id?: string
  name: string
  host: string
  port: number
  username: string
  x11?: boolean
  x11_display?: string
}

/** What is saved of a server, to save the list again. */
export function serverFields(server: RemoteServer): ServerFields {
  const { id, name, host, port, username, x11, x11_display } = server
  return { id, name, host, port, username, x11, x11_display }
}

/** The next step of a login (D122b). */
export type LoginStep = {
  kind: 'prompts' | 'host_key' | 'connected' | 'failed' | 'waiting'
  login: string | null
  name: string
  instructions: string
  banner: string
  prompts: { text: string; echo: boolean }[]
  host: string | null
  port: number | null
  algorithm: string | null
  fingerprint: string | null
  message: string | null
}

/** D122e: what is in a directory on a server, by default the terminal's current one. */
export type RemoteEntry = {
  name: string
  kind: 'file' | 'directory'
  size: number | null
  modified: number | null
  /** Named as an output the import reads (.log, .out, .output, .xyz, .cml). */
  output: boolean
}
export type RemoteListing = { server: string; path: string; entries: RemoteEntry[] }
/** D122f: where a structure went, or the file of that name already there (sent false). */
export type RemoteSent = { path: string; sent: boolean; exists: boolean }

const serverPath = (id: string) => `/remote/servers/${encodeURIComponent(id)}`
const loginPath = (id: string) => `/remote/logins/${encodeURIComponent(id)}`

function comparisonQuery(level: string | null, type: EnergyType | null): string {
  const query = new URLSearchParams()
  if (level) query.set('level', level)
  if (type) query.set('type', type)
  return query.toString()
}

export const api = {
  remoteStatus: () => request<RemoteStatus>('GET', '/remote'),
  saveServers: (servers: ServerFields[]) => request<RemoteServer[]>('PUT', '/remote/servers', { servers }),
  remoteLogin: (id: string, body: { username?: string; rows: number; cols: number }) =>
    request<LoginStep>('POST', `${serverPath(id)}/login`, body),
  remoteAnswer: (login: string, answers: string[]) =>
    request<LoginStep>('POST', `${loginPath(login)}/answer`, { answers }),
  remoteNext: (login: string) => request<LoginStep>('POST', `${loginPath(login)}/next`),
  remoteTrust: (login: string) => request<LoginStep>('POST', `${loginPath(login)}/trust`),
  remoteCancel: (login: string) => request<void>('DELETE', loginPath(login)),
  remoteLogout: (id: string) => request<void>('POST', `${serverPath(id)}/logout`),
  /** D126: let Claude write new files in the terminal's directory until log out, or stop it. */
  remoteClaudeWrites: (id: string, allow: boolean) =>
    request<void>('PUT', `${serverPath(id)}/claude-writes`, { allow }),
  /** A new shell after the last one ended, or in place of the running one (`restart`). */
  remoteShell: (id: string, rows: number, cols: number, restart = false) =>
    request<void>('POST', `${serverPath(id)}/shell`, { rows, cols, restart }),
  remoteFiles: (id: string, path?: string) =>
    request<RemoteListing>('GET', `${serverPath(id)}/files${path ? `?${new URLSearchParams({ path })}` : ''}`),
  /** Copy one output down and stage it: the import dialog's preview (D122e). */
  remoteImport: (id: string, path: string, nodeId?: string | null) =>
    request<ImportPlan>('POST', `${serverPath(id)}/import`, { paths: [path], node_id: nodeId ?? null }),
  /** Copy several outputs down and scan them as a batch import (D97, D122e). */
  remoteBatch: (id: string, paths: string[]) => request<BatchPlan>('POST', `${serverPath(id)}/batch-import`, { paths }),
  /** Write a node's coordinates as <label>.xyz into the terminal's directory (D122f). */
  remoteSend: (id: string, nodeId: string, replace = false) =>
    request<RemoteSent>('POST', `${serverPath(id)}/send`, { node_id: nodeId, replace }),
  /** D123c: read a file for the Inspect window, again on Refresh; nothing is imported. */
  inspect: (target: InspectTarget) =>
    request<Inspection>('POST', '/inspections', {
      path: target.path,
      server: target.server ?? null,
      job: target.job ?? null,
    }),
  refreshInspection: (id: string) => request<Inspection>('POST', `/inspections/${encodeURIComponent(id)}/refresh`),
  closeInspection: (id: string) => request<void>('DELETE', `/inspections/${encodeURIComponent(id)}`),
  /** Stage the inspected file (the copy made last) for the import dialog's preview. */
  importInspected: (id: string, nodeId?: string | null) =>
    request<ImportPlan>('POST', `/inspections/${encodeURIComponent(id)}/import`, { node_id: nodeId ?? null }),
  /** D135: the scan editor: files read without importing them, joined into one path. */
  openScanEditor: (targets: ScanEditorTarget[]) => request<ScanEditorState>('POST', '/scan-editor', { targets }),
  addScanFiles: (id: string, targets: ScanEditorTarget[]) =>
    request<ScanEditorState>('POST', `/scan-editor/${encodeURIComponent(id)}/files`, { targets }),
  removeEditorScan: (id: string, key: string) =>
    request<void>('DELETE', `/scan-editor/${encodeURIComponent(id)}/scans/${encodeURIComponent(key)}`),
  joinScans: (id: string, body: JoinRequest) =>
    request<JoinedPath>('POST', `/scan-editor/${encodeURIComponent(id)}/path`, body),
  compareScanPoints: (id: string, points: { scan: string; index: number }[]) =>
    request<ComparedPoint[]>('POST', `/scan-editor/${encodeURIComponent(id)}/compare`, { points }),
  matchEditorScan: (id: string, key: string, to: string) =>
    request<ScanEditorState>(
      'POST',
      `/scan-editor/${encodeURIComponent(id)}/scans/${encodeURIComponent(key)}/match`,
      { to },
    ),
  /** D138: every file read again (a server's copied again), the pieces carried onto it. */
  refreshScanEditor: (id: string, pieces: ScanPiece[]) =>
    request<ScanEditorState>('POST', `/scan-editor/${encodeURIComponent(id)}/refresh`, { pieces }),
  /** D138: the joined scan written into the server terminal's directory, never over a file. */
  saveScanToServer: (id: string, server: string, name: string, text: string) =>
    request<{ path: string; renamed: boolean }>('POST', `/scan-editor/${encodeURIComponent(id)}/save-to-server`, {
      server,
      name,
      text,
    }),
  closeScanEditor: (id: string) => request<void>('DELETE', `/scan-editor/${encodeURIComponent(id)}`),
  /** A one-time token for a server's terminal WebSocket. */
  remoteTerminal: (server: string) => request<{ token: string }>('POST', '/remote/terminals', { server }),
  claudeStatus: () => request<ClaudeStatus>('GET', '/claude'),
  claudeLaunches: () => request<LaunchQuestion[]>('GET', '/claude/launches'),
  /** A one-time token for the WebSocket showing that launch's screen. */
  claudeLaunchView: (jobId: string) =>
    request<{ token: string }>('POST', `/claude/launches/${encodeURIComponent(jobId)}/view`),
  /** A one-time token for the panel's terminal WebSocket (D92). */
  claudeSession: (resume: boolean) => request<{ token: string }>('POST', '/claude/sessions', { resume }),
  claudeAutonomy: () => request<ClaudeAutonomy>('GET', '/claude/autonomy'),
  /** D223: the switch; every running Claude terminal is stopped, as its permissions are from its start. */
  setClaudeAutonomy: (body: { on: boolean; job_limit?: number; cloud?: boolean; saga_jobs?: boolean }) =>
    request<ClaudeAutonomy>('PUT', '/claude/autonomy', body),
  /** D272b: the person's Stop of a Saga node job Claude submitted (scancel on Saga). */
  stopSagaJob: (serverId: string, attempt: string) =>
    request<{ attempt: string; job_id: string; detail: string }>(
      'POST',
      `/hpc-jobs/${encodeURIComponent(serverId)}/attempts/${encodeURIComponent(attempt)}/stop`,
    ),
  /** D312e: whether Saga jobs are paused, and the unfinished jobs Stop all would stop. Read when
   * the section shows and after each action, never on a timer. */
  sagaPauseState: (serverId: string) =>
    request<SagaPauseState>('GET', `/hpc-jobs/${encodeURIComponent(serverId)}/pause`),
  /** D312e: the person's Pause: no Saga submission, by Claude or the app, until Resume. */
  pauseSagaJobs: (serverId: string) =>
    request<{ paused: boolean }>('POST', `/hpc-jobs/${encodeURIComponent(serverId)}/pause`),
  resumeSagaJobs: (serverId: string) =>
    request<{ paused: boolean }>('POST', `/hpc-jobs/${encodeURIComponent(serverId)}/resume`),
  /** D312e: Pause, then Stop of every unfinished job; one outcome per job. */
  stopAllSagaJobs: (serverId: string) =>
    request<SagaStopAll>('POST', `/hpc-jobs/${encodeURIComponent(serverId)}/stop-all`),
  /** D320b: the node's Saga handover note (read only here; the agent writes its part). */
  nodeHandover: (nodeId: string) => request<NodeHandover>('GET', `/nodes/${encodeURIComponent(nodeId)}/handover`),
  /** D320c: the Saga lease of the open investigation, read when the section shows. */
  sagaLease: (serverId: string) => request<SagaLeaseState>('GET', `/hpc-jobs/${encodeURIComponent(serverId)}/lease`),
  /** D320c-d: the person's Take over (`force` after the warning that the lease has not lapsed);
   * the jobs Saga knows that the folder lacks are recovered, never submitted. */
  takeSagaLease: (serverId: string, force: boolean) =>
    request<SagaTakeOver>('POST', `/hpc-jobs/${encodeURIComponent(serverId)}/lease/take`, { force }),
  /** D320c: the person's Hand over: stop following here, sync, release. */
  handOverSagaLease: (serverId: string) =>
    request<{ released: boolean; sync: string | null }>(
      'POST',
      `/hpc-jobs/${encodeURIComponent(serverId)}/lease/hand-over`,
    ),
  /** D306: the open investigation's standing rules for Saga, newest first, and their limits. */
  sagaRules: () => request<{ rules: SagaRule[]; limits: SagaRuleLimits }>('GET', '/saga-rules'),
  /** D306: the person sets a rule (this page only; one active rule at a time). */
  createSagaRule: (body: { choice?: SagaRuleChoice; hours?: number; uses?: number }) =>
    request<SagaRule>('POST', '/saga-rules/create', { kind: 'scan_top_clear', ...body }),
  /** D306e: the person ends a rule at any time. */
  endSagaRule: (ruleId: string) => request<SagaRule>('POST', `/saga-rules/${encodeURIComponent(ruleId)}/end`),
  /** A long poll: answers when something changed elsewhere, the requests changed, or after `wait` s. */
  live: (since: number | null, confirmVersion: number | null, wait: number, signal?: AbortSignal) => {
    const query = new URLSearchParams({ client: CLIENT_ID, wait: String(wait) })
    // Identity changes must wake this tab even when its own close is excluded from `changed`.
    query.set('expected_investigation', investigationIdentity ?? '')
    if (since !== null) query.set('since', String(since))
    if (confirmVersion !== null) query.set('confirmations', String(confirmVersion))
    return request<Live>('GET', `/live?${query.toString()}`, undefined, signal)
  },
  /** D107: a long poll that keeps this tab counted; answers at once when the server stops. */
  presence: (wait: number, signal?: AbortSignal) => {
    const query = new URLSearchParams({ tab: CLIENT_ID, wait: String(wait) })
    return request<Presence>('GET', `/presence?${query.toString()}`, undefined, signal)
  },
  health: () => request<{ status: string }>('GET', '/health'),
  shutdownInfo: () => request<ShutdownInfo>('GET', '/shutdown'),
  shutDown: () => request<{ sync: string | null }>('POST', '/shutdown'),
  reportSelection: (selection: SelectionReport) => request<void>('PUT', '/selection', selection),
  viewState: () => request<ViewState>('GET', '/view-state'),
  saveViewState: (state: ViewState) => request<void>('PUT', '/view-state', state),
  /** `choice`: the user's pick, when the request offers choices (D303d). */
  answerClaude: (id: string, confirm: boolean, choice?: string | null) =>
    request<ClaudeRequest>('POST', `/confirmations/${id}/answer`, choice ? { confirm, choice } : { confirm }),
  // D226: this tab takes what Claude asked the page to do, and says how it went.
  claimPageCommand: (id: string) => request<void>('POST', `/page/commands/${id}/claim`),
  reportPageCommand: (id: string, report: { result?: Record<string, unknown>; error?: string }) =>
    request<void>('POST', `/page/commands/${id}/report`, report),
  /** An image the page drew for the command, saved in the investigation's exports folder. */
  savePageFile: (id: string, name: string, file: Blob) =>
    request<{ file: string }>('POST', `/page/commands/${id}/file?name=${encodeURIComponent(name)}`, file),

  currentInvestigation: () => request<Investigation | null>('GET', '/investigation'),
  createInvestigation: (folder: string, name: string) =>
    request<Investigation>('POST', '/investigations', { folder, name }),
  openInvestigation: (folder: string, force = false, upgrade = false) =>
    request<Investigation>('POST', '/investigations/open', { folder, force, upgrade }),
  cloneInvestigation: (url: string, folder: string) =>
    request<Investigation>('POST', '/investigations/clone', { url, folder }),
  /** D235: the playgrounds of the recent folders, by folder as the recent list holds it. */
  playgrounds: () => request<Record<string, PlaygroundRow[]>>('GET', '/playgrounds'),
  /** D235: make a playground of the investigation in `folder` and open it. */
  /** `name` null: the first "Playground N" not taken; `alone` (D235i): turn Work on its own on there. */
  createPlayground: (
    folder: string,
    name: string | null,
    force = false,
    upgrade = false,
    alone?: { job_limit: number; cloud: boolean; saga_jobs?: boolean },
  ) =>
    request<Investigation & { notice: string | null }>('POST', '/playgrounds', { folder, name, force, upgrade, alone }),
  playgroundDiscardPreview: (folder: string) =>
    request<PlaygroundDiscardPreview>('GET', `/playgrounds/discard-preview?folder=${encodeURIComponent(folder)}`),
  /** D235h: open the playground's original and review what merging would bring. */
  startMerge: (folder: string, force = false, upgrade = false) =>
    request<Investigation & { review: MergeReview }>('POST', '/playgrounds/merge/start', { folder, force, upgrade }),
  /** The whole merge in a session that is rolled back: counts and blockers. */
  previewMerge: (folder: string, ticked: string[]) =>
    request<MergeResult>('POST', '/playgrounds/merge/preview', { folder, ticked }),
  mergePlayground: (folder: string, ticked: string[]) =>
    request<MergeResult>('POST', '/playgrounds/merge', { folder, ticked }),
  /** D235g: the playground's folder goes to the recycle bin; closed first when it is open. */
  discardPlayground: (folder: string) => request<void>('POST', '/playgrounds/discard', { folder }),
  /** D236: the name and place Make its own investigation… starts from. */
  playgroundDetachPreview: (folder: string) =>
    request<PlaygroundDetachPreview>('GET', `/playgrounds/detach-preview?folder=${encodeURIComponent(folder)}`),
  /** D236: move the playground out of its original to `target` as its own investigation, and open it. */
  detachPlayground: (folder: string, target: string, name: string) =>
    request<Investigation & { notice: string | null }>('POST', '/playgrounds/detach', { folder, target, name }),
  /** Closing a linked investigation also pushes it; the answer is the sync state (D71). */
  closeInvestigation: () => request<SyncStatus | null>('POST', '/investigations/close'),
  syncNow: () => request<SyncStatus>('POST', '/sync'),
  linkRepository: (url: string) => request<SyncStatus>('POST', '/sync/link', { url }),
  resolveSync: (folder: string, keep: 'this' | 'github') =>
    request<SyncStatus>('POST', '/sync/resolve', { folder, keep }),
  folders: (path?: string, files = false) => {
    const query = new URLSearchParams()
    if (path) query.set('path', path)
    if (files) query.set('files', 'true')
    const text = query.toString()
    return request<FolderListing>('GET', text ? `/folders?${text}` : '/folders')
  },

  reportedSets: async () => (await request<{ sets: ReportedSet[] }>('GET', '/reported-energies')).sets,
  compareReported: (setId: string, level: string | null, type: EnergyType | null) =>
    request<ReportedComparison>('GET', `/reported-energies/${setId}/compare?${comparisonQuery(level, type)}`),
  reportedCsv: async (setId: string, level: string | null, type: EnergyType | null): Promise<Blob> =>
    (await requestBlob(`/reported-energies/${setId}/table.csv?${comparisonQuery(level, type)}`, {}, true)).blob,
  correctReported: (nodeId: string, entryId: string, changes: { printed?: string | null; note?: string }) =>
    request<unknown>('PATCH', `/reported-energies/nodes/${nodeId}/${entryId}`, changes),
  removeReported: (nodeId: string, entryId: string) =>
    request<void>('DELETE', `/reported-energies/nodes/${nodeId}/${entryId}`),
  removeReportedSet: (setId: string) => request<void>('DELETE', `/reported-energies/${setId}`),

  setNodeKind: (id: string, kind: NodeKind) => request<Node>('PUT', `/nodes/${id}/kind`, { kind }),
  /** D121: show a scan path node on an edge (null: on none); `on_edge_only` hides its box. */
  setPathEdge: (id: string, edge_id: string | null, on_edge_only?: boolean) =>
    request<Node>('PUT', `/nodes/${id}/path-edge`, { edge_id, ...(on_edge_only === undefined ? {} : { on_edge_only }) }),
  createNode: (
    fields: NodeFields & { kind?: NodeKind; xyz?: string; pos_x?: number; pos_y?: number; canvas_id?: string | null },
  ) =>
    request<Node>('POST', '/nodes', fields),
  updateNode: (id: string, fields: NodeFields) => request<Node>('PATCH', `/nodes/${id}`, fields),
  /** D139: `newNode` saves as a new node derived from this one even without calculations. */
  setGeometry: (id: string, xyz: string, newNode = false) =>
    request<{ node: Node; derived: boolean }>('PUT', `/nodes/${id}/geometry`, newNode ? { xyz, new_node: true } : { xyz }),
  /** D308: the calculation's final structure becomes the node's geometry (in the history). */
  useCalculationGeometry: (nodeId: string, calculationId: string) =>
    request<Node>('POST', `/nodes/${nodeId}/geometry-from/${calculationId}`),
  builderParts: () => request<BuilderParts>('GET', '/builder/parts'),
  builderDescribe: (
    structure: BuilderStructure,
    picks: number[],
    charge: number | null,
    multiplicity: number | null,
    ignore: [number, number][] = [],
  ) => request<BuilderDescription>('POST', '/builder/describe', { ...structure, picks, charge, multiplicity, ignore }),
  /** D143: the structure in 2D for the Ketcher drawer. */
  builderDrawing: (structure: BuilderStructure) =>
    request<{ molfile: string }>('POST', '/builder/drawing', structure),
  builderEdit: (structure: BuilderStructure, picks: number[], tool: BuilderTool, options: BuilderOptions = {}) =>
    request<BuilderEdited>('POST', '/builder/edit', { ...structure, picks, tool, ...options }),
  deletePreview: (id: string) => request<NodeDeletePreview>('GET', `/nodes/${id}/delete-preview`),
  deleteNode: (id: string) => request<unknown>('DELETE', `/nodes/${id}`),
  xyzDownloadUrl: (id: string) => investigationUrl(`/api/nodes/${id}/xyz`),

  history: (recordId?: string, limit?: number) => {
    const query = new URLSearchParams()
    if (recordId) query.set('record_id', recordId)
    if (limit) query.set('limit', String(limit))
    return request<HistoryEntry[]>('GET', query.size ? `/history?${query}` : '/history')
  },

  undoPreview: (entryId: number) => request<UndoPreview>('GET', `/history/${entryId}/undo`),
  undoImport: (entryId: number) => request<UndoPreview>('POST', `/history/${entryId}/undo`),
  /** D235j: undo a playground's merge from its history entry; the preview writes nothing. */
  mergeUndoPreview: (entryId: number) => request<MergeUndo>('GET', `/playgrounds/merge/${entryId}/undo`),
  undoMerge: (entryId: number) => request<MergeUndo>('POST', `/playgrounds/merge/${entryId}/undo`),
  /** D315: the Archive window. Plan changes nothing; Write script makes a new file in the terminal's folder. */
  archiveState: () => request<ArchiveState>('GET', '/archive'),
  archivePlan: (body: ArchivePlanIn) => request<ArchivePlan>('POST', '/archive/plan', body),
  archiveWrite: (body: ArchivePlanIn) => request<ArchiveWritten>('POST', '/archive/runs', body),
  archiveSend: (runId: number) => request<ArchiveSent>('POST', `/archive/runs/${runId}/outputs`),
  archiveReport: (runId: number) => request<ArchiveReport>('GET', `/archive/runs/${runId}/report`),
  archiveDiscard: (runId: number) => request<ArchiveRun & { note: string }>('POST', `/archive/runs/${runId}/discard`),
  archiveApply: (runId: number) => request<ArchiveApplied>('POST', `/archive/runs/${runId}/apply`),
  archiveUndoPreview: (entryId: number) => request<ArchiveUndo>('GET', `/archive/applies/${entryId}/undo`),
  undoArchive: (entryId: number) => request<ArchiveUndo>('POST', `/archive/applies/${entryId}/undo`),
  /** D315d, A231: the delete script of an applied run, as a file to save on this computer only. */
  archiveDeleteScript: async (serverId: string, runId: number): Promise<{ blob: Blob; name: string }> => {
    const { blob, headers } = await requestBlob('/archive/delete-script', { server_id: serverId, run_id: runId }, true)
    const encoded = /filename\*=UTF-8''([^;]+)/.exec(headers.get('Content-Disposition') ?? '')
    return { blob, name: encoded ? decodeURIComponent(encoded[1]) : 'delete.sh' }
  },
  /** D262h: undo a merge of two nodes from its history entry; the preview writes nothing. */
  nodeMergeUndoPreview: (entryId: number) => request<NodeMergeUndo>('GET', `/node-merges/${entryId}/undo`),
  undoNodeMerge: (entryId: number) => request<NodeMergeUndo>('POST', `/node-merges/${entryId}/undo`),

  overview: (since?: string | null) =>
    request<Overview>('GET', since ? `/overview?since=${encodeURIComponent(since)}` : '/overview'),

  settings: () => request<Settings>('GET', '/settings'),
  /** D229: take a folder off the start page's recent list; its files are not touched. */
  forgetRecent: (folder: string) =>
    request<Settings>('DELETE', `/settings/recent?folder=${encodeURIComponent(folder)}`),
  saveSettings: (
    fields: Partial<
      Pick<
        Settings,
        | 'energy_unit'
        | 'last_device'
        | 'geometry_tolerance'
        | 'duplicate_tolerance'
        | 'qh_temperature'
        | 'qh_cutoff'
        | 'standard_state'
        | 'crest_count'
        | 'hydrogens'
        | 'steric_colours'
        | 'tidy_arrow_room'
        | 'idle_hours'
        | 'theme'
        | 'profile_style'
      >
    > & {
      /** D159: the open investigation's thermochemistry becomes the default for new ones. */
      thermo_as_default?: boolean
    },
  ) => request<Settings>('PUT', '/settings', fields),

  uploadImport: (file: Blob, name: string, nodeId?: string | null) => {
    const query = new URLSearchParams({ filename: name })
    if (nodeId) query.set('node_id', nodeId)
    return request<ImportPlan>('POST', `/imports?${query.toString()}`, file)
  },
  importFromPath: (path: string, nodeId?: string | null) =>
    request<ImportPlan>('POST', '/imports/from-path', { path, node_id: nodeId ?? null }),
  previewImport: (token: string, options: ImportOptions) =>
    request<ImportPlan>('POST', `/imports/${token}/preview`, options),
  commitImport: (token: string, options: ImportOptions) =>
    request<ImportResult>('POST', `/imports/${token}/commit`, options),
  cancelImport: (token: string) => request<void>('DELETE', `/imports/${token}`),
  scanFolder: (folder: string, recursive: boolean) =>
    request<BatchPlan>('POST', '/batch-imports', { folder, recursive }),
  previewBatch: (token: string, options: BatchOptions) =>
    request<BatchPlan>('POST', `/batch-imports/${token}/preview`, options),
  commitBatch: (token: string, options: BatchOptions) =>
    request<BatchImported>('POST', `/batch-imports/${token}/commit`, options),
  cancelBatch: (token: string) => request<void>('DELETE', `/batch-imports/${token}`),

  calculations: (nodeId: string) => shared<Calculation[]>(`/nodes/${nodeId}/calculations`),
  /** D259: what removing a calculation takes with it, and the removal itself */
  calculationRemoval: (id: string) => request<CalculationRemoval>('GET', `/calculations/${id}/removal`),
  removeCalculation: (id: string, keepCoordinates = false) =>
    request<CalculationRemoval>('DELETE', `/calculations/${id}`, { keep_coordinates: keepCoordinates }),
  /** D262: what merging `sourceId` into `intoId` would do, and the merge (the source dissolves). */
  previewNodeMerge: (sourceId: string, intoId: string, options: MergeOptions = {}) =>
    request<MergePreview>('POST', `/nodes/${sourceId}/merge-preview`, { into_id: intoId, ...options }),
  mergeNodes: (sourceId: string, intoId: string, options: MergeOptions = {}) =>
    request<MergePreview>('POST', `/nodes/${sourceId}/merge/${intoId}`, options),
  /** D246: the optimized geometries a node holds, its own first. */
  nodeGeometries: (nodeId: string) => request<NodeGeometry[]>('GET', `/nodes/${nodeId}/geometries`),
  updateCalculation: (
    id: string,
    fields: Partial<LevelFields> & { geometry_level_id?: string | null; notes?: string },
  ) => request<Calculation>('PATCH', `/calculations/${id}`, fields),
  levels: () => request<Level[]>('GET', '/levels'),
  customBases: () => request<CustomBasisSummary[]>('GET', '/custom-bases'),
  customBasis: (id: string) => request<CustomBasisDetail>('GET', `/custom-bases/${id}`),
  customBasisFileUrl: (id: string, elements?: string[]) =>
    investigationUrl(`/api/custom-bases/${id}/file${elements ? `?elements=${encodeURIComponent(elements.join(','))}` : ''}`),
  updateSourceFile: (
    id: string,
    fields: Partial<Pick<SourceFile, 'original_name' | 'origin_device' | 'origin_path'>>,
  ) => request<SourceFile>('PATCH', `/source-files/${id}`, fields),
  openSourceFile: (id: string, reveal = false) =>
    request<void>('POST', `/source-files/${id}/open${reveal ? '?reveal=true' : ''}`),
  sourceFileUrl: (id: string) => investigationUrl(`/api/source-files/${id}/download`),

  canvas: () => request<Canvas>('GET', '/canvas'),

  createNote: (nodeId: string, fields: NoteFields) => request<Note>('POST', `/nodes/${nodeId}/notes`, fields),
  updateNote: (id: string, fields: NoteFields) => request<Note>('PATCH', `/notes/${id}`, fields),
  deleteNote: (id: string) => request<void>('DELETE', `/notes/${id}`),
  /** A picture for a note; the server reads its type from the bytes and cleans an SVG. */
  uploadNoteImage: (file: Blob) =>
    request<{ id: string; media_type: string; size: number }>('POST', '/note-images', file),
  savePositions: (positions: Record<string, { x: number; y: number }>) =>
    request<void>('PUT', '/positions', { positions }),

  createStep: (name: string) => request<Step>('POST', '/steps', { name }),
  updateStep: (id: string, fields: Partial<Pick<Step, 'name' | 'notes'>>) =>
    request<Step>('PATCH', `/steps/${id}`, fields),
  reorderSteps: (ids: string[]) => request<Step[]>('PUT', '/steps/order', { ids }),
  deleteStep: (id: string) => request<{ unassigned_nodes: number }>('DELETE', `/steps/${id}`),

  createBranch: (fields: BranchFields) => request<Branch>('POST', '/branches', fields),
  updateBranch: (id: string, fields: BranchFields) => request<Branch>('PATCH', `/branches/${id}`, fields),
  deleteBranch: (id: string) => request<{ unassigned_nodes: number }>('DELETE', `/branches/${id}`),
  arrangeBranch: (id: string) => request<{ moved: number }>('POST', `/branches/${id}/arrange`),
  splitNode: (id: string, branches: { name: string; colour?: string }[]) =>
    request<Branch[]>('POST', `/nodes/${id}/split`, { branches }),

  createTransition: (source_id: string, target_id: string, sides?: TransitionSides) =>
    request<Transition>('POST', '/transitions', { source_id, target_id, ...sides }),
  updateTransition: (id: string, fields: Partial<Pick<Transition, 'status' | 'notes' | 'source_side' | 'target_side'>>) =>
    request<Transition>('PATCH', `/transitions/${id}`, fields),
  deleteTransition: (id: string) => request<void>('DELETE', `/transitions/${id}`),
  /** D264: the user's review of an edge Claude proposed. */
  acceptProposal: (id: string) => request<Transition>('POST', `/transitions/${id}/accept`),
  acceptHighProposals: () => request<Transition[]>('POST', '/transitions/accept-high'),
  rejectProposal: (id: string) => request<void>('POST', `/transitions/${id}/reject`),
  fixProposal: (id: string, end: 'source' | 'target', node_id: string) =>
    request<Transition>('POST', `/transitions/${id}/fix`, { end, node_id }),
  attachSpecies: (id: string, species_id: string, direction: SpeciesDirection, count: number) =>
    request<Transition>('PUT', `/transitions/${id}/species`, { species_id, direction, count }),
  detachSpecies: (id: string, speciesId: string) =>
    request<Transition>('DELETE', `/transitions/${id}/species/${speciesId}`),

  // D152: the UI starts no outgoing branch; the API still takes one (the agent's create_group).
  createGroup: (member_ids: string[], label: string) =>
    request<Group>('POST', '/groups/reconnect', { member_ids, label, outgoing: null }),
  updateGroup: (id: string, fields: GroupFields) => request<Group>('PATCH', `/groups/${id}`, fields),
  addToGroup: (id: string, node_ids: string[]) => request<Group>('POST', `/groups/${id}/members`, { node_ids }),
  reorderGroup: (id: string, ids: string[]) => request<Group>('PUT', `/groups/${id}/order`, { ids }),
  removeFromGroup: (id: string, node_id: string) => request<Group>('DELETE', `/groups/${id}/members/${node_id}`),
  groupDeletePreview: (id: string) => request<GroupDeletePreview>('GET', `/groups/${id}/delete-preview`),
  dissolveGroup: (id: string, restore_branches: boolean) =>
    request<void>('POST', `/groups/${id}/dissolve`, { restore_branches }),
  deleteGroup: (id: string) => request<unknown>('DELETE', `/groups/${id}`),

  // D193: sub-investigations. `with_groups`: a member given alone moves its whole group (asked first).
  createSubInvestigation: (fields: {
    label: string
    ids: string[]
    face_id?: string | null
    with_groups?: boolean
    canvas_id?: string | null
    pos_x?: number
    pos_y?: number
  }) => request<SubInvestigation>('POST', '/sub-investigations', fields),
  moveToCanvas: (ids: string[], target_id: string | null, with_groups = false) =>
    request<{ moved: number }>('POST', '/sub-investigations/move', { ids, target_id, with_groups }),
  updateSubInvestigation: (id: string, fields: SubInvestigationFields) =>
    request<SubInvestigation>('PATCH', `/sub-investigations/${id}`, fields),
  dissolveSubInvestigation: (id: string) => request<{ moved: number }>('POST', `/sub-investigations/${id}/dissolve`),
  subDeletePreview: (id: string) => request<SubDeletePreview>('GET', `/sub-investigations/${id}/delete-preview`),
  deleteSubInvestigation: (id: string) => request<unknown>('DELETE', `/sub-investigations/${id}`),

  energyOptions: () => request<EnergyOptions>('GET', '/energies/options'),
  energyView: (level: string, type: EnergyType, reference: string | null, bsse = false) =>
    request<EnergyView>(
      'GET',
      `/energies/view?level=${encodeURIComponent(level)}&type=${type}` +
        (reference ? `&reference=${encodeURIComponent(reference)}` : '') +
        (bsse ? '&bsse=true' : ''),
    ),
  /** D189: `follow` false lists the ways on from the last id without walking. */
  /** D228: `back` grows the pathway at its start, along the transitions that lead in. */
  extendPathway: (path: string[], branchId?: string | null, follow = true, back = false) =>
    request<Pathway>('POST', '/pathways/extend', { path, branch_id: branchId ?? null, follow, back }),
  pathwayAlternatives: (path: string[], at: number) =>
    request<PathAlternative[]>('POST', '/pathways/alternatives', { path, at }),
  pathwayPlacements: (paths: { path: string[]; branch_id: string | null }[], nodeId: string) =>
    request<PathPlacement[]>('POST', '/pathways/placements', { paths, node_id: nodeId }),
  branchPathway: (branchId: string) => request<Pathway>('GET', `/branches/${branchId}/pathway`),
  profiles: (body: ProfileRequest) => request<Profiles>('POST', '/energies/profile', body),
  energyTable: (body: ProfileRequest) => request<EnergyTable>('POST', '/energies/table', body),
  energyTableCsv: async (body: ProfileRequest): Promise<Blob> =>
    (await requestBlob('/energies/table.csv', body)).blob,

  /** D79: the investigation as one read-only HTML file, with the drawer's pathways (A30). */
  exportSnapshot: async (
    paths: { ids: string[]; branch_id: string | null; shifts?: PathShift[]; colour?: string | null }[],
    referenceId: string | null,
    view: SharedViewState,
    profileReferenceId: string | null = null,
    includeOrigins = true, // D310
  ): Promise<{ blob: Blob; name: string }> => {
    const { blob, headers } = await requestBlob(
      '/snapshot',
      {
        paths,
        reference_id: referenceId,
        view,
        profile_reference_id: profileReferenceId,
        include_origins: includeOrigins,
      },
      true,
    )
    const header = headers.get('Content-Disposition') ?? ''
    const encoded = /filename\*=UTF-8''([^;]+)/.exec(header)
    return { blob, name: encoded ? decodeURIComponent(encoded[1]) : 'investigation read-only.html' }
  },

  modes: (calculationId: string) => request<Modes>('GET', `/calculations/${calculationId}/modes`),
  steps: (calculationId: string) => request<Steps>('GET', `/calculations/${calculationId}/steps`),
  irc: (nodeId: string) => request<Irc>('GET', `/nodes/${nodeId}/irc?structures=true`),
  makeIrcNode: (nodeId: string, direction: IrcDirection) =>
    request<{ node_id: string }>('POST', `/nodes/${nodeId}/irc/${direction}/node`),
  ircSummary: (nodeId: string) => request<IrcSummary>('GET', `/nodes/${nodeId}/irc/summary`),
  removeIrcFile: (nodeId: string, sourceFileId: string) =>
    request<void>('DELETE', `/nodes/${nodeId}/irc/files/${sourceFileId}`),
  useStep: (calculationId: string, frame: number) =>
    request<{ node: Node; derived: boolean }>('POST', `/calculations/${calculationId}/steps/${frame}/use`),
  trimSteps: (calculationId: string, body: { remove?: number[]; restore?: number[] }) =>
    request<{ steps: Steps; node: Node; moved: number | null }>('POST', `/calculations/${calculationId}/steps/trim`, body),
  previewTrim: (calculationId: string, body: { remove?: number[]; restore?: number[] }) =>
    request<Trim>('POST', `/calculations/${calculationId}/steps/trim-preview`, body),
  overlay: (body: OverlayRequest) => request<Overlay>('POST', '/overlay', body),
  scanPathPlan: (body: ScanPathRequest) => request<ScanPathPlan>('POST', '/scan-paths/plan', body),
  jobs: (refresh = false) => request<CloudJob[]>('GET', `/jobs?detail=true${refresh ? '&refresh=true' : ''}`),
  job: (id: string) => request<CloudJob>('GET', `/jobs/${encodeURIComponent(id)}?refresh=true`),
  startJob: (id: string) => request<CloudJob>('POST', `/jobs/${encodeURIComponent(id)}/start`),
  fetchJob: (id: string) =>
    request<{ branch: string; files: string[] }>('POST', `/jobs/${encodeURIComponent(id)}/fetch`),
  importPath: (id: string, again = false) =>
    request<{ node_id: string; label: string; on_edge: boolean }>(
      'POST',
      `/jobs/${encodeURIComponent(id)}/import-path${again ? '?again=true' : ''}`,
    ),
  localTools: (atoms?: number) => request<LocalTools>('GET', `/local/tools${atoms ? `?atoms=${atoms}` : ''}`),
  installLocalTools: () => request<LocalTools>('POST', '/local/tools/install'),
  installGxtb: () => request<LocalTools>('POST', '/local/tools/gxtb'),
  /** D237: `accept` says the user accepted the model's licence */
  installMace: (accept: boolean) => request<LocalTools>('POST', '/local/tools/mace', { accept_licence: accept }),
  saveLocalResources: (body: { cores: number | null; memory_mb: number | null }) =>
    request<LocalTools>('PUT', '/local/tools', body),
  localJobs: () => request<LocalJob[]>('GET', '/local/jobs'),
  /** D238: a TS guess between two structures joined by an edge, run on this computer */
  startTsGuess: (body: {
    start_id: string
    end_id: string
    start_member_id?: string | null
    end_member_id?: string | null
    pairs?: [number, number][] | null
    /** D239: also correct the saddle with PBE single points */
    correct?: boolean
  }) => request<LocalJob>('POST', '/local/ts-guess', body),
  /** D297, D318b: a scan path between two structures joined by an edge, run on this computer by a fixed recipe */
  startLocalScanPath: (
    body: ScanPathRequest & {
      held: { end: 'start' | 'end'; atoms: number[] }[]
      drive?: { atoms: number[]; from: number; to: number }[]
      /** D318b: whether the staged scan runs before the concerted one */
      drive_order?: 'together' | 'staged'
      constrain?: { atoms: number[]; value: number }[]
      points: number
      method?: string
    },
  ) => request<LocalJob>('POST', '/scan-paths/local', body),
  /** D261: push a minimum off an imaginary mode of one of its local frequency jobs */
  startFixMode: (body: { node_id: string; calculation_id: string }) => request<LocalJob>('POST', '/local/fix-mode', body),
  /** D240: a single point of each node's structure on this computer, one job per node */
  startSinglePoints: (body: { node_ids: string[]; level: string; geometry_of?: Record<string, string> }) =>
    request<LocalJob[]>('POST', '/local/single-points', body),
  startRefine: (body: {
    node_id: string
    method: string
    charge: number | null
    multiplicity: number | null
    constraints?: LocalConstraints | null
    core?: number[] | null
    transition?: boolean
    reacting?: number[] | null
    frequencies?: boolean | null
    scan?: LocalScan | null
    /** D258: start from another of the node's geometries, or from XYZ text */
    start_geometry_of?: string | null
    xyz?: string | null
    /** D260: offer to replace the node's geometry at the job's level */
    replace?: boolean
  }) => request<LocalJob>('POST', '/local/jobs', body),
  localCore: (body: {
    node_id: string
    core?: number[] | null
    seeds?: number[] | null
    charge?: number | null
    multiplicity?: number | null
  }) => request<LocalCore>('POST', '/local/core', body),
  /** D318: what a CREST conformer search of the node would use, and where it can run */
  conformerPlan: (nodeId: string) =>
    request<ConformerPlan>('GET', `/conformer-search/plan?node_id=${encodeURIComponent(nodeId)}`),
  startConformerSearch: (body: { node_id: string; level: string; window: number; where: 'local' | 'cloud' }) =>
    request<{ where: 'local' | 'cloud'; job: LocalJob | CloudJob; start_error: string | null }>('POST', '/conformer-search', body),
  /** D318: a finished search's crest_conformers.xyz, to open in the CREST import preview */
  localEnsemble: (id: string) => requestText(`/local/jobs/${encodeURIComponent(id)}/ensemble`),
  cloudEnsemble: (id: string) => requestText(`/jobs/${encodeURIComponent(id)}/ensemble`),
  cancelLocalJob: (id: string) => request<LocalJob>('POST', `/local/jobs/${encodeURIComponent(id)}/cancel`),
  importLocalJob: (id: string, derived = false) =>
    request<LocalJob>('POST', `/local/jobs/${encodeURIComponent(id)}/import`, derived ? { derived } : undefined),
  /** D263c: a finished mode-follow's ends matched against the nodes (A184) */
  followModeEnds: (id: string) => request<FollowModeEnds>('GET', `/local/jobs/${encodeURIComponent(id)}/ends`),
  /** D260: import replacing the node's geometry at the job's level (after the user's confirm) */
  replaceWithLocalJob: (id: string) => request<LocalJob>('POST', `/local/jobs/${encodeURIComponent(id)}/replace`),
  atomMatch: (startId: string, endId: string, pairs: [number, number][] = []) =>
    request<AtomMatch>('POST', '/atom-match', { start_id: startId, end_id: endId, pairs }),
  /** D243: the end saved in the start's numbering, in place or as a new derived node. */
  saveAtomMatch: (startId: string, endId: string, pairs: [number, number][] = []) =>
    request<{ node: Node; derived: boolean }>('POST', '/atom-match/save', { start_id: startId, end_id: endId, pairs }),
  energyProfiles: () => request<EnergyProfile[]>('GET', '/energy-profiles'),
  createEnergyProfile: (body: { name?: string; paths?: ProfilePath[]; reference_id?: string | null }) =>
    request<EnergyProfile>('POST', '/energy-profiles', body),
  updateEnergyProfile: (id: string, body: { name?: string; paths?: ProfilePath[]; reference_id?: string | null }) =>
    request<EnergyProfile>('PATCH', `/energy-profiles/${id}`, body),
  duplicateEnergyProfile: (id: string) => request<EnergyProfile>('POST', `/energy-profiles/${id}/duplicate`),
  deleteEnergyProfile: (id: string) => request<void>('DELETE', `/energy-profiles/${id}`),
  alignmentSets: () => request<AlignmentSet[]>('GET', '/alignment-sets'),
  createAlignmentSet: (name: string, atoms: Record<string, number[]>) =>
    request<AlignmentSet>('POST', '/alignment-sets', { name, atoms }),
  updateAlignmentSet: (id: string, fields: { name?: string; atoms?: Record<string, number[] | null> }) =>
    request<AlignmentSet>('PATCH', `/alignment-sets/${id}`, fields),
  deleteAlignmentSet: (id: string) => request<void>('DELETE', `/alignment-sets/${id}`),
  selectivities: () => request<Selectivity[]>('GET', '/selectivities'),
  createSelectivity: (fields: SelectivityFields & { name: string }) =>
    request<Selectivity>('POST', '/selectivities', fields),
  updateSelectivity: (id: string, fields: SelectivityFields) =>
    request<Selectivity>('PATCH', `/selectivities/${id}`, fields),
  deleteSelectivity: (id: string) => request<void>('DELETE', `/selectivities/${id}`),
  selectivityResult: (id: string) => request<SelectivityResult>('GET', `/selectivities/${id}/result`),
  turnovers: () => request<Turnover[]>('GET', '/turnovers'),
  createTurnover: (fields: TurnoverFields & { name: string }) => request<Turnover>('POST', '/turnovers', fields),
  updateTurnover: (id: string, fields: TurnoverFields) => request<Turnover>('PATCH', `/turnovers/${id}`, fields),
  deleteTurnover: (id: string) => request<void>('DELETE', `/turnovers/${id}`),
  turnoverResult: (id: string) => request<TurnoverResult>('GET', `/turnovers/${id}/result`),
  equilibria: () => request<Equilibrium[]>('GET', '/equilibria'),
  createEquilibrium: (fields: EquilibriumFields & { name: string }) =>
    request<Equilibrium>('POST', '/equilibria', fields),
  updateEquilibrium: (id: string, fields: EquilibriumFields) =>
    request<Equilibrium>('PATCH', `/equilibria/${id}`, fields),
  deleteEquilibrium: (id: string) => request<void>('DELETE', `/equilibria/${id}`),
  equilibriumResult: (id: string) => request<EquilibriumResult>('GET', `/equilibria/${id}/result`),
  stericProfiles: () => request<StericProfile[]>('GET', '/steric-profiles'),
  createStericProfile: (fields: StericProfileFields) => request<StericProfile>('POST', '/steric-profiles', fields),
  updateStericProfile: (id: string, fields: StericProfileFields) =>
    request<StericProfile>('PATCH', `/steric-profiles/${id}`, fields),
  deleteStericProfile: (id: string) => request<void>('DELETE', `/steric-profiles/${id}`),
  computeSterics: (id: string, nodeIds: string[], maps = false) =>
    request<StericComputed[]>('POST', `/steric-profiles/${id}/compute`, { node_ids: nodeIds, maps }),
  stericDifference: (id: string, firstId: string, secondId: string) =>
    request<StericMap>('POST', `/steric-profiles/${id}/difference`, { first_id: firstId, second_id: secondId }),
  stericTableCsv: async (id: string, nodeIds: string[]): Promise<Blob> =>
    (await requestBlob(`/steric-profiles/${id}/table.csv`, { node_ids: nodeIds })).blob,
}

export const STATUS_LABEL: Record<string, string> = Object.fromEntries(
  STATUSES.map((s) => [s.value, s.label]),
)

/** Rejected and superseded items are drawn faded (03 §3). */
export const FADED_STATUSES = new Set<string>(['rejected', 'superseded'])

/** The display unit until the settings arrive (D28), and its factor, the backend's
 * `units.HARTREE_IN["kcal/mol"]` (P17). */
export const DEFAULT_ENERGY_UNIT = 'kcal/mol'
export const HARTREE_IN_KCAL_MOL = 627.5094740631

/** The hartree to `unit` factor from the backend's `factors` (P17). Without the settings
 * (`factors` empty) only the default unit is known. Any other unit is an error, never a factor
 * of 1, which would show hartree labelled with another unit. */
export function energyFactor(unit: string, factors: Record<string, number>): number {
  const factor = Object.hasOwn(factors, unit) ? factors[unit] : unit === DEFAULT_ENERGY_UNIT ? HARTREE_IN_KCAL_MOL : undefined
  if (factor === undefined || !Number.isFinite(factor)) throw new Error(`Unknown energy unit '${unit}'`)
  return factor
}

/** The display unit of `settings` and its factor; kcal/mol before the settings load. */
export function displayUnit(settings: Pick<Settings, 'energy_unit' | 'energy_factors'> | null | undefined): {
  unit: string
  factor: number
} {
  const unit = settings?.energy_unit ?? DEFAULT_ENERGY_UNIT
  return { unit, factor: energyFactor(unit, settings?.energy_factors ?? {}) }
}

/** Energies are stored in hartree; the factors come from the backend (P17). */
export function convertEnergy(hartree: number, unit: string, factors: Record<string, number>): number {
  return hartree * energyFactor(unit, factors)
}

/** A relative energy in the display unit, with the unit's decimals (EN-9). */
export function formatDelta(hartree: number | null, settings: Settings | null): string {
  if (hartree === null) return 'n/a'
  const unit = settings?.energy_unit ?? DEFAULT_ENERGY_UNIT
  const value = convertEnergy(hartree, unit, settings?.energy_factors ?? {})
  const text = value.toFixed(settings?.energy_decimals[unit] ?? 2)
  return /^-0\.?0*$/.test(text) ? text.slice(1) : text // no "-0.00"
}

/** "G_qh (298.15 K, 100 cm⁻¹)": G_qh is always shown with its parameters (D58). */
export type StandardState = '1 atm' | '1 M'

/** D95: G(1 M) − G(1 atm) of one molecule in hartree, RT ln(V_m / 1 L mol⁻¹) with V_m = RT / 1 atm;
 * the backend's `thermochem.standard_state_correction`, for the Settings text only. */
export function standardStateCorrection(temperature: number): number {
  // As the backend: at or below 0 K the logarithm has no value.
  if (!(temperature > 0) || !Number.isFinite(temperature)) throw new RangeError('The temperature must be above zero')
  const R = 8.31446261815323
  const joulesPerHartree = 4.184 * 627.5094740631 * 1000
  return (R * temperature * Math.log(((R * temperature) / 101325) * 1000)) / joulesPerHartree
}

/** The energy type as shown. G and G_qh always name their standard state, 1 atm included (D95,
 * D160). G is the files' own, at its frequency jobs' temperatures (`jobTemperatures`); G_qh is at
 * the G_qh temperature and cutoff (D58). */
export function energyTypeName(
  type: EnergyType,
  temperature?: number,
  cutoff?: number,
  standardState?: StandardState,
  jobTemperatures?: number[],
): string {
  const state = standardState ?? '1 atm'
  if (type === 'G') {
    const shown = (jobTemperatures ?? []).map((t) => `${t} K`).join(', ')
    return shown ? `G (${state}, ${shown})` : `G (${state})`
  }
  if (type !== 'G_qh') return type
  if (temperature === undefined) return `G_qh (${state})`
  return `G_qh (${temperature} K, ${cutoff} cm⁻¹, ${state})`
}

/** D160: G(c) − G(1 atm) of one molecule in hartree: the 1 M shift plus RT ln(c / 1 M); the
 * backend's `concentrations.correction`, for the node panel's text only. */
export function concentrationCorrection(temperature: number, value: Concentration): number {
  const molarity = value.kind === '1 M' ? 1 : (value.molarity ?? 1)
  // The backend stores only molarities above zero (`concentrations.clean`); ln(0) has no value.
  if (!(molarity > 0) || !Number.isFinite(molarity)) throw new RangeError('The concentration must be above zero')
  const joulesPerHartree = 4.184 * 627.5094740631 * 1000
  return standardStateCorrection(temperature) + (8.31446261815323 * temperature * Math.log(molarity)) / joulesPerHartree
}

/** D160: a free species' concentration as shown, "neat THF, 12.3 M". */
export function concentrationText(value: Concentration): string {
  if (value.kind === '1 M') return '1 M'
  if (value.kind === 'molar') return `${value.molarity} M`
  return `neat ${value.solvent || 'solvent'}, ${value.molarity} M`
}

/** D139: the structure the Edit structure window holds: its atoms and the bonds the user added
 * or removed (atom pairs from 0), which decide which atoms move together. D140: the atoms changed
 * in the window and what Minimize keeps. */
export type BuilderStructure = {
  rows: GeometryRows
  added: [number, number][]
  removed: [number, number][]
  changed: number[]
  holds: BuilderHold[]
  /** D145: the coordinates Minimize takes the bonds and the metals' shape from, so Minimize
   * again stays put; Minimize sets it and any other change of the atoms drops it. */
  minimized_from?: GeometryRows | null
  /** D146: whether those Minimizes kept the metals' shape or relaxed them. */
  minimized_metals?: 'keep' | 'relax' | null
}

/** D140: one atom frozen, or a distance, angle or dihedral (2 to 4 atoms) held at `value`. */
export type BuilderHold = { atoms: number[]; value: number | null }

export type BuilderTool =
  | 'distance'
  | 'angle'
  | 'dihedral'
  | 'rotate'
  | 'bond'
  | 'element'
  | 'delete'
  | 'add_atom'
  | 'fragment'
  | 'molecule'
  | 'freeze'
  | 'unfreeze'
  | 'hold'
  | 'release'
  | 'minimize'
  | 'smiles'
  | 'hydrogens'
  | 'drawing'
  | 'redraw'
  | 'flip'

export type BuilderOptions = {
  value?: number
  /** The end atom whose side moves; left out: the smaller side. */
  move?: number | null
  element?: string
  name?: string
  atoms?: GeometryRows
  what?: string
  present?: boolean
  with_hydrogens?: boolean
  /** release: which hold. */
  index?: number
  /** minimize: every atom, not only the changed ones and two bonds round them. */
  everything?: boolean
  /** minimize: keep each metal's shape, or relax it to UFF's bond lengths and the nearest
   * ideal shape (D146). */
  metals?: 'keep' | 'relax'
  /** smiles, or fragment: a SMILES with one * where it attaches (D141). */
  smiles?: string
  /** drawing: Ketcher's MOL file, a fragment with an attachment point (D142); redraw: the
   * structure drawn again, put back onto it (D143). */
  molfile?: string
  /** hydrogens: until each picked atom has this many bonds; left out: its usual number. */
  bonds?: number
  /** flip: bonds (atom pairs from 0) left out when finding what turns (D166). */
  ignore?: [number, number][]
}

export type BuilderParts = { fragments: string[]; molecules: string[] }

export type BuilderDescription = {
  formula: string
  atom_count: number
  kind: 'distance' | 'angle' | 'dihedral' | null
  value: number | null
  bonded: boolean | null
  /** Each end's side: how many atoms move with it, and whether it is the whole side (false:
   * the sides are joined, so only the end atom and the atoms bonded to it alone move). */
  sides: { atom: number; count: number; whole: boolean }[]
  default_side: number | null
  electrons_note: string | null
  /** D166, three atoms picked: how many atoms Flip would turn; when the fragment is tied to the
   * rest, the bonds of the shortest way round (atom pairs from 0); why it cannot flip. */
  flip?: { count: number; tie: [number, number][]; error: string | null } | null
}

export type BuilderEdited = BuilderStructure & { picks: number[]; message: string }

/** Geometry as stored in history entries: [[element, x, y, z], ...]. */
export type GeometryRows = [string, number, number, number][]

export function geometryToXyz(rows: GeometryRows, comment = ''): string {
  const lines = rows.map(
    ([el, x, y, z]) =>
      `${el.padEnd(2)} ${x.toFixed(8).padStart(14)} ${y.toFixed(8).padStart(14)} ${z.toFixed(8).padStart(14)}`,
  )
  return [String(rows.length), comment, ...lines].join('\n') + '\n'
}
