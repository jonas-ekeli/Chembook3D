import type { BuildKind } from './components/BuildMechanism'
// The state of every window, menu and dialog App can have open, in one object, so that a switch
// of investigation closes them all but those `closedWindows` lists (D323).

import { useCallback, useRef, useState } from 'react'
import type {
  HistoryEntry,
  InspectTarget,
  MergeReview,
  Node,
  RemoteServer,
  ScanEditorTarget,
  SyncConflict,
  TransitionSides,
} from './api'
import type { CanvasTarget } from './components/Canvas'

export type LockPrompt = {
  folder: string
  host?: string
  openedAt?: string
  canForce?: boolean
  /** D235: what Open anyway (or Upgrade) does instead of opening the folder: make a playground of it. */
  again?: (force: boolean, upgrade: boolean) => void
}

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

export type Windows = {
  picker: 'open' | 'create' | null
  lockPrompt: LockPrompt | null
  /** D184: `section` is the Settings section the palette opened the dialog on. */
  settings: { section?: string } | null
  bases: boolean // D94
  jobs: boolean // D115
  localJobs: boolean // D213
  // D315: the Archive window, and the offer made when a terminal names an archive report
  archiving: { server: string | null; run: number | null } | null
  archiveOffer: { server: string; run: number | null } | null
  refineNode: string | null // D213: its Refine geometry dialog
  conformerNode: string | null // D318: its Conformer search dialog
  // D262: the Merge window: the node kept, and the one merged into it (null: picked, for a free species)
  nodeMerge: [Node, Node | null] | null
  singlePoint: string[] | null // D240: the nodes of a single point dialog
  // D89: the group whose member order list is open
  ordering: string | null
  linking: boolean // Git sync (D71)
  shuttingDown: boolean // D180: asked from the investigation menu
  cloning: { url: string; name: string } | 'address' | null
  conflict: SyncConflict | null
  upgrade: Pick<LockPrompt, 'folder' | 'again'> | null
  // D235: the folder whose New playground… dialog is open
  playgroundFor: { folder: string; name: string } | null
  discarding: string | null
  // D236: the playground whose Make its own investigation… dialog is open
  detaching: string | null
  merging: { folder: string; review: MergeReview } | null
  // D184: the right-click menu, the command palette and the shortcut list
  menu: { x: number; y: number; target: CanvasTarget } | null
  palette: boolean
  shortcuts: boolean
  // D193: the dialogs that move things onto another canvas; an arrow drawn to a closed box, to
  // end at a node inside.
  subDialog: { kind: 'new' | 'move'; ids: string[] } | null
  boxEnd: { source: string; target: string; sides: TransitionSides } | null
  undoing: HistoryEntry | null // D102
  importRequest: ImportRequest | null
  // D97: the folder whose outputs are being imported at once.
  batchFolder: string | null
  // D122e: "Import from here" on a server's tab, then the files chosen there.
  remoteFiles: RemoteServer | null
  remoteBatch: { server: string; paths: string[] } | null
  // D123c: the files shown in the Inspect window. D129: several are one list, stepped through in
  // the window; a new list replaces it.
  inspecting: { id: number; targets: InspectTarget[] } | null
  ircNode: string | null // D131: the node whose IRC window is open
  editingNode: string | null // D139: the Edit structure window's node
  // D135: the files the scan editor opened with; a new list opens a new editor.
  scanEditing: { id: number; targets: ScanEditorTarget[] } | null
  // D85: the pinned note being written: an existing one by id, or a new one on a node.
  noteEditing: { noteId: string } | { nodeId: string } | null
  building: BuildKind | false // D263a, D343: the start dialog of "Build mechanism from …"
  sharing: 'ask' | 'saving' | null // D79: the read-only copy's dialog
}

const NONE: Windows = {
  picker: null,
  lockPrompt: null,
  settings: null,
  bases: false,
  jobs: false,
  localJobs: false,
  archiving: null,
  archiveOffer: null,
  refineNode: null,
  conformerNode: null,
  nodeMerge: null,
  singlePoint: null,
  ordering: null,
  linking: false,
  shuttingDown: false,
  cloning: null,
  conflict: null,
  upgrade: null,
  playgroundFor: null,
  discarding: null,
  detaching: null,
  merging: null,
  menu: null,
  palette: false,
  shortcuts: false,
  subDialog: null,
  boxEnd: null,
  undoing: null,
  importRequest: null,
  batchFolder: null,
  remoteFiles: null,
  remoteBatch: null,
  inspecting: null,
  ircNode: null,
  editingNode: null,
  scanEditing: null,
  noteEditing: null,
  building: false,
  sharing: null,
}

/** The windows after a switch of investigation: all closed but those named here. `leaving`: an
 * investigation was shown until now; `opening`: one is shown next. */
export function closedWindows(now: Windows, leaving: boolean, opening: boolean): Windows {
  // These ask about the switch itself, or lead to it.
  const { picker, lockPrompt, cloning, upgrade, playgroundFor, detaching, shuttingDown, shortcuts } = now
  return {
    ...NONE,
    picker,
    lockPrompt,
    cloning,
    upgrade,
    playgroundFor,
    detaching,
    shuttingDown,
    shortcuts,
    // The Inspect window and the scan editor also work from the start page: only those opened
    // in an investigation close with it.
    ...(leaving ? {} : { inspecting: now.inspecting, scanEditing: now.scanEditing }),
    // Not on closing: a discarded playground is closed before its dialog has the answer.
    ...(opening ? {} : { discarding: now.discarding }),
  }
}

/** Opens a window, or changes what it shows; a function is given what it shows now. */
export type Show = <K extends keyof Windows>(
  name: K,
  value: Windows[K] | ((current: Windows[K]) => Windows[K]),
) => void

export function useDialogs() {
  const [windows, setWindows] = useState<Windows>(NONE)
  const show: Show = useCallback((name, value) => {
    setWindows((now) => {
      const next = typeof value === 'function' ? value(now[name]) : value
      return Object.is(next, now[name]) ? now : { ...now, [name]: next }
    })
  }, [])
  const hide = useCallback((name: keyof Windows) => show(name, NONE[name]), [show])
  const closeAll = useCallback(
    (leaving: boolean, opening: boolean) => setWindows((now) => closedWindows(now, leaving, opening)),
    [],
  )
  // One count for both: each new list of files is a new window.
  const opened = useRef(0)
  const inspect = useCallback(
    (targets: InspectTarget[]) => {
      if (targets.length === 0) return
      opened.current += 1
      show('inspecting', { id: opened.current, targets })
    },
    [show],
  )
  const openScanEditor = useCallback(
    (targets: ScanEditorTarget[]) => {
      opened.current += 1
      show('scanEditing', { id: opened.current, targets })
    },
    [show],
  )
  return { windows, show, hide, closeAll, inspect, openScanEditor }
}
