// D184: the right-click menus, also offered by the command palette (paletteEntries.ts). Every
// entry runs what a panel, the outline or a bar already does: directly when App holds it, else
// asked of the panel (`ask`), which runs its own code with its own checks and dialogs.

import {
  api,
  STATUS_LABEL,
  STATUSES,
  type Canvas,
  type Group,
  type Investigation,
  type Node,
  type Status,
  type SubInvestigation,
  type SyncStatus,
  type Transition,
} from './api'
import type { Selection } from './canvasView'
import type { CanvasTarget } from './components/Canvas'
import type { MenuHeading } from './components/ContextMenu'
import type { MenuItem } from './components/MoreMenu'
import { SyncState } from './components/SyncDialogs'
import { MOD, PALETTE_KEY } from './commands'
import type { IconName } from './icons'
import { nodeName } from './names'
import { groupActions, selectionActions } from './panelActions'
import { subName } from './subCanvas'
import { TIDY_MODES } from './tidy'
import { errorText } from './util'

/** One import dialog at a time; dropped files wait in a queue (WF-04: one or more files). */
export type ImportRequest = {
  targetId: string | null
  files: File[]
  position: { x: number; y: number } | null
  /** Create a free species rather than a node (D69). */
  species?: boolean
  /** D122e: an output on an SSH server instead of a file here. */
  remote?: { server: string; path: string }
  /** D123c: the file read in the Inspect window, staged from its copy. */
  inspection?: { id: string; name: string }
  /** D137: a joined scan from the scan editor, shown on this edge only. */
  pathEdge?: string | null
  /** D318: a conformer search's ensemble, with the level, charge and multiplicity it ran with. */
  ensemble?: { method: string; charge: number; multiplicity: number }
}

export type InspectorSelection = Selection | { kind: 'branch'; id: string }

/** D314 (d): where one node or group fits on the pathways of a profile (`entries` null: asking). */
export type PlaceEntry = { label: string; side: 'after' | 'before' | null; at: number; why: string | null }
export type Placing = { id: string; profile: string | null; entries: PlaceEntry[] }

/** What the menus read and run: App builds it anew each render, so an entry acts on the records
 * of the render its menu was built from. */
export type MenuContext = {
  // The records shown, and what is chosen among them.
  investigation: Investigation
  canvas: Canvas
  subs: SubInvestigation[]
  expanded: Set<string>
  referenceId: string | null
  multi: string[]
  multiNodes: Node[]
  multiGroups: Group[]
  multiSubs: SubInvestigation[]
  placing: Placing | null
  /** Set while there is a Tidy to undo. */
  tidyUndo: object | null
  sync: SyncStatus | null
  syncing: boolean

  // What the entries run.
  ask: (target: string, action: string) => void
  reload: () => void
  setError: (error: string) => void
  setView: (view: 'canvas' | 'history' | 'analyses') => void
  setDrawerOpen: (open: boolean) => void
  setPalette: (open: boolean) => void
  setShortcuts: (open: boolean) => void
  setSelection: (selection: InspectorSelection) => void
  setMulti: (ids: string[]) => void
  goTo: (id: string) => void
  setCanvasId: (id: string) => void
  toggleGroup: (id: string) => void
  orderGroup: (id: string) => void
  addNode: (position?: { x: number; y: number }) => void
  setImportRequest: (request: ImportRequest) => void
  importOnto: (id: string) => void
  copyXyz: (node: Node) => void
  setReferenceId: (id: string) => void
  setEditingNode: (id: string) => void
  setRefineNode: (id: string) => void
  setSinglePoint: (ids: string[]) => void
  setConformerNode: (id: string) => void
  setNodeMerge: (merge: [Node, Node | null]) => void
  setIrcNode: (id: string) => void
  setNoteEditing: (note: { nodeId: string }) => void
  setSubDialog: (dialog: { kind: 'new' | 'move'; ids: string[] }) => void
  undoTidy: () => void
  setPicker: (picker: 'open' | 'create') => void
  close: () => void
  syncNow: () => void
  setLinking: (linking: boolean) => void
  setShareError: (error: string | null) => void
  setShareOrigins: (origins: boolean) => void
  setSharing: (sharing: 'ask') => void
  setArchiving: (archiving: { server: string | null; run: number | null }) => void
  setShowBases: (show: boolean) => void
  setShuttingDown: (shuttingDown: boolean) => void
}

/** An edge's end as the scan editor lists it: the node's label, or the group's. */
export function endLabel(canvas: Canvas, id: string): string {
  const node = canvas.nodes.find((n) => n.id === id)
  if (node) return nodeName(node)
  const group = canvas.groups.find((g) => g.id === id)
  return group ? group.label || 'Group' : '?'
}

function syncItems(app: MenuContext): MenuItem[] {
  const { investigation, sync, syncing, syncNow, setLinking } = app
  return investigation.playground
    ? []
    : [
        investigation.linked
          ? {
              label: 'Sync with GitHub',
              icon: 'branch',
              detail: <SyncState status={sync} busy={syncing} />,
              disabled: syncing,
              onSelect: syncNow,
              separated: true,
            }
          : { label: 'Sync with GitHub…', icon: 'branch', onSelect: () => setLinking(true), separated: true },
      ]
}

// D180: the investigation menu's commands; the palette offers them too (D184).
export function investigationItems(app: MenuContext): MenuItem[] {
  const {
    investigation, setPicker, close, setShareError, setShareOrigins, setSharing, setArchiving, setShowBases,
    setShuttingDown,
  } = app
  return [
    { label: 'New investigation…', icon: 'plus', onSelect: () => setPicker('create') },
    { label: 'Open investigation…', icon: 'folder', onSelect: () => setPicker('open') },
    { label: 'Close investigation', icon: 'x', onSelect: close },
    // D235: a playground stays on this computer, so it has no Sync (Q71)
    ...syncItems(app),
    {
      label: 'Share read-only copy…',
      icon: 'share',
      title: 'Save a read-only HTML file to send to others (D79)',
      onSelect: () => {
        setShareError(null)
        setShareOrigins(true)
        setSharing('ask')
      },
    },
    ...(investigation.playground || investigation.read_only
      ? []
      : [
          {
            label: 'Archive to long-term storage…',
            icon: 'folder' as const,
            title: 'Copy the calculations from the work cluster to long-term storage, sorted as the investigation is (D315)',
            onSelect: () => setArchiving({ server: null, run: null }),
          },
        ]),
    {
      label: 'Basis sets',
      icon: 'book',
      title: 'The saved custom basis sets, to inspect and download (D94)',
      onSelect: () => setShowBases(true),
    },
    {
      label: 'Shut down Chembook3D',
      icon: 'power',
      danger: true,
      separated: true,
      title: 'Close the investigation and stop Chembook3D',
      onSelect: () => setShuttingDown(true),
    },
  ]
}

export function nodeOrSpeciesName(n: Node) {
  return n.label || (n.kind === 'species' ? 'Untitled species' : 'Untitled node')
}

function startPathway(app: MenuContext) {
  const { setView, setDrawerOpen, ask } = app
  setView('canvas')
  setDrawerOpen(true)
  ask('drawer', 'start')
}

/** D314 (d): the drawer adds `id` to the pathway (by its place in the profile) as it has it now. */
function placeOnProfile(app: MenuContext, profile: string, side: 'after' | 'before', at: number, id: string) {
  const { setView, setDrawerOpen, ask } = app
  setView('canvas')
  setDrawerOpen(true)
  ask('drawer', `place:${side}:${at}:${id}:${profile}`)
}

/** D314 (d): "Add to energy profile ▸": where `id` fits on each pathway of the profile open in
 * the drawer, and starting a new pathway with it. */
function addToProfile(app: MenuContext, id: string, separated: boolean): MenuItem {
  const { placing } = app
  const found = placing?.id === id ? placing : null
  return {
    label: 'Add to energy profile',
    icon: 'chart',
    separated,
    onSelect: () => undefined,
    aside: found ? undefined : '…',
    title: found ? undefined : 'Looking for where it fits',
    items: [
      ...(found?.entries ?? []).map(
        (entry): MenuItem => ({
          label: entry.label,
          disabled: !entry.side,
          title: entry.why ?? undefined,
          onSelect: () => entry.side && found?.profile && placeOnProfile(app, found.profile, entry.side, entry.at, id),
        }),
      ),
      { label: 'Start a new pathway here', separated: !!found?.entries.length, onSelect: () => startPathway(app) },
    ],
  }
}

function statusItems(app: MenuContext, current: Status, set: (status: Status) => Promise<unknown>): MenuItem {
  const { reload, setError } = app
  return {
    label: 'Status',
    icon: 'clock',
    aside: STATUS_LABEL[current],
    onSelect: () => undefined,
    items: STATUSES.map((s) => ({
      label: s.label,
      checked: s.value === current,
      onSelect: () => void set(s.value).then(reload, (err: unknown) => setError(errorText(err))),
    })),
  }
}

// D193: "Move to…" and "Move into new sub-investigation…", for a record or the selection.
function moveItems(app: MenuContext, ids: string[]): MenuItem[] {
  const { setSubDialog } = app
  return [
    { label: 'Move to…', icon: 'layers', separated: true, onSelect: () => setSubDialog({ kind: 'move', ids }) },
    {
      label: 'Move into new sub-investigation…',
      icon: 'layers',
      onSelect: () => setSubDialog({ kind: 'new', ids }),
    },
  ]
}

export function nodeItems(app: MenuContext, node: Node): MenuItem[] {
  const {
    canvas, referenceId, ask, setReferenceId, importOnto, setEditingNode, setRefineNode, setSinglePoint,
    setConformerNode, setNodeMerge, setIrcNode, setSelection, setMulti, setNoteEditing, copyXyz,
  } = app
  const species = node.kind === 'species'
  const others = canvas.groups.filter((g) => g.id !== node.group_id)
  const items: (MenuItem | false)[] = [
    {
      label: 'Open 3D view',
      icon: 'cube',
      shortcut: 'Space',
      disabled: !node.xyz,
      detail: node.xyz ? undefined : 'No coordinates yet',
      onSelect: () => ask(node.id, 'open-3d'),
    },
    !species && {
      label: referenceId === node.id ? 'Energy reference' : 'Set as energy reference',
      icon: 'target',
      shortcut: 'R',
      disabled: referenceId === node.id,
      onSelect: () => setReferenceId(node.id),
    },
    {
      label: species ? 'Import output onto species…' : 'Import output onto node…',
      icon: 'upload',
      shortcut: 'I',
      onSelect: () => importOnto(node.id),
    },
    { label: 'Edit structure in 3D…', icon: 'pencil', onSelect: () => setEditingNode(node.id) },
    node.atom_count > 0 && { label: 'Refine geometry…', icon: 'flask', onSelect: () => setRefineNode(node.id) },
    node.atom_count > 0 && { label: 'Single point on this computer…', icon: 'flask', onSelect: () => setSinglePoint([node.id]) },
    node.atom_count > 0 && { label: 'Conformer search (CREST)…', icon: 'flask', onSelect: () => setConformerNode(node.id) },
    species &&
      node.atom_count > 0 && {
        label: 'Merge another species into this one…',
        icon: 'layers',
        title: 'D262: the other free species dissolves into this one, its calculations moving onto it',
        onSelect: () => setNodeMerge([node, null]),
      },
    !species &&
      node.role === 'transition_state' && { label: 'IRC…', icon: 'wave', onSelect: () => setIrcNode(node.id) },
    !species && addToProfile(app, node.id, true),
    !species && {
      label: 'Add to group',
      icon: 'group',
      disabled: others.length === 0,
      title: others.length ? undefined : 'There is no group yet',
      onSelect: () => undefined,
      items: others.map((g) => ({
        label: g.label || 'Group',
        onSelect: () => {
          // A20: the selection inspector's Add to group, with the group and this node selected.
          setSelection(null)
          setMulti([g.id, node.id])
          ask('selection', 'add-to-group')
        },
      })),
    },
    { ...statusItems(app, node.status, (status) => api.updateNode(node.id, { status })), separated: species },
    !species && { label: 'Add pinned note', icon: 'note', onSelect: () => setNoteEditing({ nodeId: node.id }) },
    ...(species ? [] : moveItems(app, [node.id])),
    {
      label: 'Copy xyz',
      icon: 'copy',
      shortcut: `${MOD} C`,
      separated: true,
      disabled: !node.xyz,
      onSelect: () => copyXyz(node),
    },
    {
      label: species ? 'Delete species…' : 'Delete node…',
      icon: 'trash',
      shortcut: 'Del',
      danger: true,
      onSelect: () => ask(node.id, 'delete'),
    },
  ]
  return items.filter((item): item is MenuItem => !!item)
}

export function groupItems(app: MenuContext, group: Group): MenuItem[] {
  const { canvas, expanded, toggleGroup, referenceId, setReferenceId, orderGroup, ask } = app
  const open = expanded.has(group.id)
  const items: (MenuItem | false)[] = [
    { label: open ? 'Collapse group' : 'Expand group', icon: 'group', onSelect: () => toggleGroup(group.id) },
    {
      label: referenceId === group.id ? 'Energy reference' : 'Set as energy reference',
      icon: 'target',
      shortcut: 'R',
      disabled: referenceId === group.id,
      onSelect: () => setReferenceId(group.id),
    },
    addToProfile(app, group.id, false),
    group.member_ids.length > 1 && { label: 'Order members…', icon: 'arrowdown', onSelect: () => orderGroup(group.id) },
    ...groupActions(group, canvas).map(
      (action, index): MenuItem => ({
        label: action.label,
        icon: action.key === 'overlay' ? 'cube' : action.key === 'single-point' ? 'flask' : 'target',
        title: action.title,
        disabled: action.disabled,
        separated: index === 0,
        onSelect: () => ask(group.id, action.key),
      }),
    ),
    ...moveItems(app, [group.id]),
    {
      label: 'Remove group…',
      icon: 'trash',
      shortcut: 'Del',
      danger: true,
      separated: true,
      onSelect: () => ask(group.id, 'remove'),
    },
  ]
  return items.filter((item): item is MenuItem => !!item)
}

export function subItems(app: MenuContext, sub: SubInvestigation): MenuItem[] {
  const { setCanvasId, expanded, toggleGroup, ask } = app
  return [
    { label: 'Open', icon: 'enter', onSelect: () => setCanvasId(sub.id) },
    {
      label: expanded.has(sub.id) ? 'Collapse' : 'Expand here',
      icon: 'layers',
      onSelect: () => toggleGroup(sub.id),
    },
    ...moveItems(app, [sub.id]),
    {
      label: 'Remove sub-investigation…',
      icon: 'trash',
      shortcut: 'Del',
      danger: true,
      separated: true,
      onSelect: () => ask(sub.id, 'remove'),
    },
  ]
}

export function edgeItems(app: MenuContext, edge: Transition): MenuItem[] {
  const { canvas, goTo, ask } = app
  return [
    { label: `Go to start: ${endLabel(canvas, edge.source_id)}`, icon: 'arrowright', onSelect: () => goTo(edge.source_id) },
    { label: `Go to end: ${endLabel(canvas, edge.target_id)}`, icon: 'arrowright', onSelect: () => goTo(edge.target_id) },
    { ...statusItems(app, edge.status, (status) => api.updateTransition(edge.id, { status })), separated: true },
    { label: 'Free species…', icon: 'flask', onSelect: () => ask(edge.id, 'species') },
    {
      label: 'Delete transition…',
      icon: 'trash',
      shortcut: 'Del',
      danger: true,
      separated: true,
      onSelect: () => ask(edge.id, 'delete'),
    },
  ]
}

const SELECTION_ICONS: Record<string, IconName> = {
  'add-to-group': 'group',
  'create-group': 'group',
  overlay: 'cube',
  match: 'link',
  merge: 'layers',
  'scan-path': 'wave',
  'ts-guess': 'flask',
  'single-point': 'flask',
  sterics: 'target',
  selectivity: 'chart',
  equilibrium: 'chart',
}

// D199, D207: each way Tidy can lay the cards out.
function tidyItems(app: MenuContext, what: 'tidy' | 'tidy-all'): MenuItem[] {
  const { ask } = app
  return TIDY_MODES.map(({ mode: layout, label, title }) => ({ label, title, onSelect: () => ask('canvas', `${what}:${layout}`) }))
}

export function selectionItems(app: MenuContext): MenuItem[] {
  const { canvas, multi, multiNodes, multiGroups, ask, tidyUndo, undoTidy } = app
  return [
    ...(multiNodes.length + multiGroups.length >= 2 ? selectionActions(multiNodes, multiGroups, canvas) : []).map(
      (action): MenuItem => ({
        label: action.label,
        icon: SELECTION_ICONS[action.key],
        title: action.title,
        disabled: action.disabled,
        separated: action.key === 'match' || action.key === 'selectivity',
        onSelect: () => ask('selection', action.key),
      }),
    ),
    ...moveItems(app, multi),
    { label: 'Fit to selection', icon: 'fit', shortcut: 'F', separated: true, onSelect: () => ask('canvas', 'fit') },
    { label: 'Tidy selection', icon: 'tidy', onSelect: () => ask('canvas', 'tidy'), items: tidyItems(app, 'tidy') },
    ...(tidyUndo ? [{ label: 'Undo tidy', icon: 'undo', onSelect: undoTidy } satisfies MenuItem] : []),
  ]
}

function paneItems(app: MenuContext, at: { x: number; y: number }): MenuItem[] {
  const { addNode, setImportRequest, ask, tidyUndo, undoTidy, setPalette, setShortcuts } = app
  return [
    { label: 'Add node here', icon: 'plus', onSelect: () => addNode(at) },
    {
      label: 'Import file here…',
      icon: 'upload',
      onSelect: () => setImportRequest({ targetId: null, files: [], position: at }),
    },
    { label: 'Fit view', icon: 'fit', shortcut: 'F', separated: true, onSelect: () => ask('canvas', 'fit-all') },
    { label: 'Tidy canvas', icon: 'tidy', onSelect: () => ask('canvas', 'tidy-all'), items: tidyItems(app, 'tidy-all') },
    ...(tidyUndo ? [{ label: 'Undo tidy', icon: 'undo', onSelect: undoTidy } satisfies MenuItem] : []),
    { label: 'Search and commands…', icon: 'search', shortcut: PALETTE_KEY, onSelect: () => setPalette(true) },
    { label: 'Keyboard shortcuts', icon: 'keyboard', shortcut: '?', onSelect: () => setShortcuts(true) },
  ]
}

export function stepName(canvas: Canvas, id: string | null) {
  const step = id ? canvas.steps.find((s) => s.id === id) : undefined
  return step ? step.name || 'Unnamed step' : null
}

export function branchName(canvas: Canvas, id: string | null) {
  const branch = id ? canvas.branches.find((b) => b.id === id) : undefined
  return branch ? branch.name || 'Unnamed branch' : null
}

/** The open menu's heading and entries; none when its record is gone. */
export function menuContent(
  app: MenuContext,
  menu: { target: CanvasTarget } | null,
): { label: string; heading: MenuHeading; items: MenuItem[] } | null {
  const { canvas, subs, multiNodes, multiGroups, multiSubs } = app
  if (!menu) return null
  const { target } = menu
  if (target.kind === 'node') {
    const node = canvas.nodes.find((n) => n.id === target.id)
    if (!node) return null
    const detail = [node.role === 'transition_state' ? 'TS' : null, stepName(canvas, node.step_id)].filter(Boolean).join(' · ')
    return {
      label: 'Node actions',
      heading: { title: nodeOrSpeciesName(node), detail: detail || undefined },
      items: nodeItems(app, node),
    }
  }
  if (target.kind === 'group') {
    const group = canvas.groups.find((g) => g.id === target.id)
    if (!group) return null
    const count = group.member_ids.length
    return {
      label: 'Group actions',
      heading: { title: group.label || 'Group', detail: `group · ${count} member${count === 1 ? '' : 's'}` },
      items: groupItems(app, group),
    }
  }
  if (target.kind === 'sub') {
    const sub = subs.find((b) => b.id === target.id)
    if (!sub) return null
    return {
      label: 'Sub-investigation actions',
      heading: { title: subName(sub), detail: 'sub-investigation' },
      items: subItems(app, sub),
    }
  }
  if (target.kind === 'edge') {
    const edge = canvas.transitions.find((t) => t.id === target.id)
    if (!edge) return null
    return {
      label: 'Transition actions',
      heading: {
        title: `${endLabel(canvas, edge.source_id)} → ${endLabel(canvas, edge.target_id)}`,
        detail: 'transition',
      },
      items: edgeItems(app, edge),
    }
  }
  if (target.kind === 'selection') {
    if (multiNodes.length + multiGroups.length + multiSubs.length < 2) return null
    const parts = [
      multiNodes.length && `${multiNodes.length} node${multiNodes.length === 1 ? '' : 's'}`,
      multiGroups.length && `${multiGroups.length} group${multiGroups.length === 1 ? '' : 's'}`,
      multiSubs.length && `${multiSubs.length} sub-investigation${multiSubs.length === 1 ? '' : 's'}`,
    ].filter(Boolean)
    return { label: 'Selection actions', heading: { title: `${parts.join(' and ')} selected` }, items: selectionItems(app) }
  }
  if (target.kind === 'pane')
    return { label: 'Canvas actions', heading: { title: 'Canvas' }, items: paneItems(app, target.at) }
  return null
}
