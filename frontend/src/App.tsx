import { ReactFlowProvider } from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  api,
  HISTORY_PAGE,
  displayUnit,
  ApiError,
  setInvestigationIdentity,
  energyTypeName,
  STATUS_LABEL,
  STATUSES,
  SYNC_PROBLEMS,
  syncMessage,
  type Canvas,
  type EnergyOptions,
  type EnergyType,
  type EnergyView,
  type Group,
  type GroupLayout,
  type HistoryEntry,
  type Investigation,
  type MergeResult,
  type MergeUndo,
  type MergeReview,
  type PlaygroundRow,
  type Node,
  type Note,
  type NoteLayout,
  type InspectTarget,
  type LocalJob,
  type ScanEditorTarget,
  type RemoteServer,
  type RemoteStatus,
  type Settings,
  type Status,
  type SubInvestigation,
  type SyncConflict,
  type Transition,
  type TransitionSides,
  type SyncStatus,
  type ViewState,
} from './api'
import { pathwayLabels, pathwayLegend } from './profileStyle'
import { hiddenCount, NO_FILTERS, openProposals, type Filters, type Selection, type ViewMode } from './canvasView'
import { BasisSetsDialog } from './components/BasisSets'
import { BoxEndDialog, MoveToDialog, NewSubDialog, SubInspector } from './components/SubInvestigations'
import { canvasOf, chainOf, contentsText, placeText, subName, subsOf, transitionCanvas, visibleCanvases } from './subCanvas'
import { CloudJobsDialog } from './components/CloudJobsDialog'
import { useScanPathImports } from './cloudJobs'
import { LocalJobsDialog } from './components/LocalJobsDialog'
import { RefineDialog } from './components/RefineDialog'
import { ConformerSearchDialog } from './components/ConformerSearchDialog'
import { MergeNodesDialog, UndoNodeMergeDialog } from './components/MergeNodesDialog'
import { SinglePointDialog } from './components/SinglePointDialog'
import { scanText, tsCheckText, useLocalJobs } from './localJobs'
import { CanvasPane, type CanvasEnergy, type CanvasContextMenu, type CanvasTarget, type TidySides } from './components/Canvas'
import { EnergyDrawer, type DrawerPath, type DrawerView } from './components/EnergyDrawer'
import { downloadBlob, errorText } from './util'
import { SavedPositions, withPositions } from './savedPositions'
import { FilterMenu } from './components/FilterMenu'
import { FolderPicker } from './components/FolderPicker'
import { BuildMechanismDialog } from './components/BuildMechanism'
import type { BuildRun } from './components/ClaudePanel'
import { GModelBadge } from './components/GModelBadge'
import { HistoryList } from './components/HistoryList'
import { SettingsDialog } from './components/SettingsDialog'
import { SETTINGS_SECTIONS } from './settingsSections'
import { UndoImportDialog } from './components/UndoImportDialog'
import { BatchImportDialog } from './components/BatchImportDialog'
import { ImportDialog } from './components/ImportDialog'
import { InspectWindow } from './components/InspectWindow'
import { ArchiveWindow, UndoArchiveDialog } from './components/ArchiveWindow'
import { runOfReport } from './archive'
import { ScanEditor } from './components/ScanEditor'
import { OpenScanEditor } from './scanEditor'
import { IrcWindow } from './components/IrcWindow'
import { StructureEditor } from './components/StructureEditor'
import { RemoteFilesDialog } from './components/RemoteFilesDialog'
import { Modal } from './components/Modal'
import {
  DetachPlaygroundDialog,
  DiscardPlaygroundDialog,
  MergePlaygroundDialog,
  UndoMergeDialog,
  NewPlaygroundDialog,
  PlaygroundBand,
} from './components/Playgrounds'
import { NodeInspector } from './components/NodeInspector'
import { NoteEditor } from './components/NoteEditor'
import { Outline } from './components/Outline'
import { Overview } from './components/Overview'
import { AnalysesView } from './components/Analyses'
import { ClaudeRequestDialog } from './components/ClaudeRequestDialog'
import { SidePanel, type SideTab } from './components/SidePanel'
import { HPC, hpcLabel } from './hpc'
import { LaunchNotices, ShutDownDialog } from './components/ShutDown'
import { isShuttingDown } from './lifecycle'
import { StartPage } from './components/StartPage'
import { Menu, type MenuItem } from './components/MoreMenu'
import { TIDY_MODES, type Positions, type TidyBox, type TidyLink } from './tidy'
import { ContextMenu, type MenuHeading } from './components/ContextMenu'
import { CommandPalette, KeyListener, ShortcutsDialog } from './components/CommandPalette'
import {
  dialogOpen,
  isPaletteKey,
  MAC,
  MOD,
  PALETTE_KEY,
  request,
  typingIn,
  type PaletteEntry,
  type Request,
} from './commands'
import { cardEnergy, minus } from './cardEnergy'
import { Icon, type IconName } from './icons'
import { useLive } from './live'
import { usePageCommands, type PageResult } from './pageCommands'
import type { HydrogenMode } from './chem'
import { nodeName, recordNames } from './names'
import { HydrogenDisplay, StericColourSetting, type StericColours } from './display'
import { setTheme } from './theme'
import { EnergyNotes } from './components/EnergyNotes'
import {
  CloneDialog,
  ConflictDialog,
  LinkDialog,
  SyncChip,
  SyncState,
  UpgradeDialog,
} from './components/SyncDialogs'
import {
  BranchInspector,
  GroupInspector,
  GroupOrderDialog,
  SelectionInspector,
  TransitionInspector,
} from './components/PathwayInspectors'
import { groupActions, selectionActions } from './panelActions'
import { useStable } from './stable'

type LockPrompt = {
  folder: string
  host?: string
  openedAt?: string
  canForce?: boolean
  /** D235: what Open anyway (or Upgrade) does instead of opening the folder: make a playground of it. */
  again?: (force: boolean, upgrade: boolean) => void
}

/** One import dialog at a time; dropped files wait in a queue (WF-04: one or more files). */
type ImportRequest = {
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

/** An edge's end as the scan editor lists it: the node's label, or the group's. */
function endLabel(canvas: Canvas, id: string): string {
  const node = canvas.nodes.find((n) => n.id === id)
  if (node) return nodeName(node)
  const group = canvas.groups.find((g) => g.id === id)
  return group ? group.label || 'Group' : '?'
}

type InspectorSelection = Selection | { kind: 'branch'; id: string }

const EMPTY_CANVAS: Canvas = { nodes: [], species: [], steps: [], branches: [], transitions: [], groups: [], notes: [] }

function readMode(): ViewMode {
  try {
    const stored = localStorage.getItem('chembook3d.mode')
    return stored === 'structure' || stored === 'energy' ? stored : 'compact'
  } catch {
    return 'compact'
  }
}

/** The display settings every 3D view, card and steric map reads, and what opens the scan
 * editor from inside a panel (D135). */
function Displays({
  hydrogens,
  sterics,
  scanEditor,
  children,
}: {
  hydrogens: HydrogenMode
  sterics: { colours: StericColours; setColours: (colours: StericColours) => void }
  scanEditor: (targets: ScanEditorTarget[]) => void
  children: ReactNode
}) {
  return (
    <HydrogenDisplay value={hydrogens}>
      <StericColourSetting value={sterics}>
        <OpenScanEditor.Provider value={scanEditor}>{children}</OpenScanEditor.Provider>
      </StericColourSetting>
    </HydrogenDisplay>
  )
}

function App() {
  const [investigation, setInvestigation] = useState<Investigation | null | undefined>(undefined)
  const identity = useRef<string | null | undefined>(undefined)
  const identityVersion = useRef(0)
  const [settings, setSettings] = useState<Settings | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  // D84: the steric maps' colours, changed from the settings or beside any map.
  const stericColours = useMemo(
    () => ({
      colours: settings?.steric_colours ?? 'blue',
      setColours: (steric_colours: StericColours) => {
        api.saveSettings({ steric_colours }).then(setSettings, (err: unknown) => setError(errorText(err)))
      },
    }),
    [settings?.steric_colours],
  )
  // D185: the theme follows the setting once it has loaded (index.html set it from its mirror).
  const themeChoice = settings?.theme
  useEffect(() => {
    if (themeChoice) setTheme(themeChoice)
  }, [themeChoice])
  const [picker, setPicker] = useState<'open' | 'create' | null>(null)
  const [lockPrompt, setLockPrompt] = useState<LockPrompt | null>(null)
  const [showSettings, setShowSettings] = useState(false)
  // D184: the Settings section the palette opened the dialog on.
  const [settingsSection, setSettingsSection] = useState<string | undefined>(undefined)
  const [showBases, setShowBases] = useState(false) // D94
  const [showJobs, setShowJobs] = useState(false) // D115
  const [showLocalJobs, setShowLocalJobs] = useState(false) // D213
  // D315: the Archive window, and the offer made when a terminal names an archive report
  const [archiving, setArchiving] = useState<{ server: string | null; run: number | null } | null>(null)
  const [archiveOffer, setArchiveOffer] = useState<{ server: string; run: number | null } | null>(null)
  const [refineNode, setRefineNode] = useState<string | null>(null) // D213: its Refine geometry dialog
  const [conformerNode, setConformerNode] = useState<string | null>(null) // D318: its Conformer search dialog
  // D262: the Merge window: the node kept, and the one merged into it (null: picked, for a free species)
  const [nodeMerge, setNodeMerge] = useState<[Node, Node | null] | null>(null)
  const [singlePoint, setSinglePoint] = useState<string[] | null>(null) // D240: the nodes of a single point dialog
  // D89: the group whose member order list is open
  const [ordering, setOrdering] = useState<string | null>(null)
  // Git sync (D71)
  const [sync, setSync] = useState<SyncStatus | null>(null)
  const [syncing, setSyncing] = useState(false)
  const [linking, setLinking] = useState(false)
  const [shuttingDown, setShuttingDown] = useState(false) // D180: asked from the investigation menu
  const [canvasTools, setCanvasTools] = useState<HTMLDivElement | null>(null) // D180: Fit and Export
  const [cloning, setCloning] = useState<{ url: string; name: string } | 'address' | null>(null)
  const [conflict, setConflict] = useState<SyncConflict | null>(null)
  const [upgrade, setUpgrade] = useState<Pick<LockPrompt, 'folder' | 'again'> | null>(null)
  // D235: the start page's playgrounds, and the folder whose New playground… dialog is open
  const [playgroundRows, setPlaygroundRows] = useState<Record<string, PlaygroundRow[]>>({})
  const [playgroundFor, setPlaygroundFor] = useState<{ folder: string; name: string } | null>(null)
  const [discarding, setDiscarding] = useState<string | null>(null)
  // D236: the playground whose Make its own investigation… dialog is open
  const [detaching, setDetaching] = useState<string | null>(null)
  const [merging, setMerging] = useState<{ folder: string; review: MergeReview } | null>(null)

  const [view, setView] = useState<'canvas' | 'history' | 'analyses'>('canvas')
  // D83, D86: the selectivity or turnover to show when the Analyses view opens
  const [openAnalysis, setOpenAnalysis] = useState<string | null>(null)
  const [canvas, setCanvas] = useState<Canvas>(EMPTY_CANVAS)
  // Whether the open investigation's canvas has arrived. Until it has, the canvas and the drawer
  // are not drawn: against the empty canvas, every pathway of a saved profile that arrived first
  // would be listed as one that lost a node (D221).
  const [canvasIn, setCanvasIn] = useState(false)
  const [selection, setSelection] = useState<InspectorSelection>(null)
  const [multi, setMulti] = useState<string[]>([])
  // One thing is shown in the inspector; choosing it ends any multi-selection.
  const choose = (next: InspectorSelection) => {
    setSelection(next)
    setMulti([])
  }
  const [focus, setFocus] = useState<{ id: string; n: number } | null>(null)
  // Centre the canvas on a card; the count makes a repeat on the same card a new request.
  const focusOn = (id: string) => setFocus((f) => ({ id, n: (f?.n ?? 0) + 1 }))
  // Done with, so a canvas drawn again later keeps the view it remembers.
  const clearFocus = useCallback(() => setFocus(null), [])
  // D184: the right-click menu, the command palette, the shortcut list, and the action a menu
  // asked of the panel that holds it.
  const [menu, setMenu] = useState<{ x: number; y: number; target: CanvasTarget } | null>(null)
  const [palette, setPalette] = useState(false)
  const [shortcuts, setShortcuts] = useState(false)
  const [asked, setAsked] = useState<Request | null>(null)
  const ask = (target: string, action: string) => setAsked(request(target, action))
  // D314 (d): where the node or group the menu (or the palette) is on fits on the pathways of the
  // profile the drawer has open, asked for when it opens (`entries` is null while asking).
  type PlaceEntry = { label: string; side: 'after' | 'before' | null; at: number; why: string | null }
  const [placing, setPlacing] = useState<{ id: string; profile: string | null; entries: PlaceEntry[] } | null>(null)
  // A right-click selects what it is on, as a click does, and opens its menu; on a node or
  // group of a multi-selection it keeps the selection and offers the selection's actions.
  const openMenu: CanvasContextMenu = useCallback(
    (target, point) => {
      setNotice(null)
      if (target.kind === 'node' || target.kind === 'group' || target.kind === 'sub') {
        if (multi.length >= 2 && multi.includes(target.id)) {
          setMenu({ ...point, target: { kind: 'selection' } })
          return
        }
        setSelection({ kind: target.kind, id: target.id })
        setMulti([])
      } else if (target.kind === 'edge') {
        setSelection({ kind: 'edge', id: target.id })
        setMulti([])
      } else if (target.kind === 'selection' && multi.length < 2) {
        return
      }
      setMenu({ ...point, target })
    },
    [multi],
  )
  const [mode, setMode] = useState<ViewMode>(readMode)
  const [filters, setFilters] = useState<Filters>(NO_FILTERS)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  // D193: the sub-investigation whose canvas is open (none: the main canvas); the dialogs that
  // move things onto another canvas; an arrow drawn to a closed box, to end at a node inside.
  const [canvasId, setCanvasId] = useState<string | null>(null)
  const [subDialog, setSubDialog] = useState<{ kind: 'new' | 'move'; ids: string[] } | null>(null)
  const [boxEnd, setBoxEnd] = useState<{ source: string; target: string; sides: TransitionSides } | null>(null)
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [historyAsked, setHistoryAsked] = useState(HISTORY_PAGE) // D330
  const [undoing, setUndoing] = useState<HistoryEntry | null>(null) // D102
  const [refreshKey, setRefreshKey] = useState(0)
  const [importRequest, setImportRequest] = useState<ImportRequest | null>(null)
  // D97: the folder whose outputs are being imported at once.
  const [batchFolder, setBatchFolder] = useState<string | null>(null)
  // D122e: "Import from here" on a server's tab, then the files chosen there.
  const [remoteFiles, setRemoteFiles] = useState<RemoteServer | null>(null)
  const [remoteBatch, setRemoteBatch] = useState<{ server: string; paths: string[] } | null>(null)
  // D123c: the files shown in the Inspect window. D129: several are one list, stepped through in
  // the window; a new list replaces it.
  const [inspecting, setInspecting] = useState<{ id: number; targets: InspectTarget[] } | null>(null)
  const [ircNode, setIrcNode] = useState<string | null>(null) // D131: the node whose IRC window is open
  const [editingNode, setEditingNode] = useState<string | null>(null) // D139: the Edit structure window's node
  const inspectCount = useRef(0)
  const inspect = useCallback((targets: InspectTarget[]) => {
    if (targets.length === 0) return
    inspectCount.current += 1
    setInspecting({ id: inspectCount.current, targets })
  }, [])
  // D135: the files the scan editor opened with; a new list opens a new editor.
  const [scanEditing, setScanEditing] = useState<{ id: number; targets: ScanEditorTarget[] } | null>(null)
  const openScanEditor = useCallback((targets: ScanEditorTarget[]) => {
    inspectCount.current += 1
    setScanEditing({ id: inspectCount.current, targets })
  }, [])
  // D85: the pinned note being written: an existing one by id, or a new one on a node.
  const [noteEditing, setNoteEditing] = useState<{ noteId: string } | { nodeId: string } | null>(null)
  const [inspectorWidth, setInspectorWidth] = useState(520)
  // Energies (FR-EN-01): one level and one energy type for the whole view (EN-2, INV-5).
  const [energyOptions, setEnergyOptions] = useState<EnergyOptions | null>(null)
  const [energyLevel, setEnergyLevel] = useState<string | null>(null)
  const [energyType, setEnergyType] = useState<EnergyType>('G')
  const [energyView, setEnergyView] = useState<EnergyView | null>(null)
  const [edgeEnergies, setEdgeEnergies] = useState(true)
  // D161: add each node's counterpoise BSSE at the level; off by default and never remembered.
  const [withBsse, setWithBsse] = useState(false)
  const [referenceId, setReferenceId] = useState<string | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  // D92, D122: the side panel's tab (Claude or an SSH server), or null when it is hidden.
  const [sideTab, setSideTab] = useState<SideTab | null>(null)
  // D263a: "Build mechanism from folder…": its start dialog, the build the Claude panel of the
  // investigation in `folder` is to start, and the start page's card, which makes a new
  // investigation first.
  const [building, setBuilding] = useState(false)
  const [buildRun, setBuildRun] = useState<(BuildRun & { folder: string }) | null>(null)
  const buildAfterCreate = useRef(false)
  // FR-INV-02: the folder dialog stays open while an investigation is created, and says why one
  // could not be; `createAttempt` tells an answer to a dialog since closed or changed.
  const [creating, setCreating] = useState(false)
  const [createProblem, setCreateProblem] = useState<{ message: string; existing: string | null } | null>(null)
  const createAttempt = useRef(0)
  const [remote, setRemote] = useState<RemoteStatus | null>(null)
  const loadRemote = useCallback(() => api.remoteStatus().then(setRemote, () => undefined), [])
  // A cd in a server's terminal: Send to and Import from here follow it without a reload (D122).
  const followCwd = useCallback(
    (id: string, cwd: string | null) =>
      setRemote((r) => r && { ...r, servers: r.servers.map((s) => (s.id === id ? { ...s, cwd } : s)) }),
    [],
  )
  useEffect(() => {
    void loadRemote()
  }, [loadRemote])
  // D79: the read-only copy exports the drawer's pathways, or one per branch (A30).
  const [drawerPaths, setDrawerPaths] = useState<DrawerPath[]>([])
  // D205: the reference of the drawer's open profile, apart from the node cards' `referenceId`.
  const [drawerReference, setDrawerReference] = useState<string | null>(null)
  const drawerShown = useCallback((paths: DrawerPath[], reference: string | null) => {
    setDrawerPaths(paths)
    setDrawerReference(reference)
  }, [])
  // D105: the drawer's tab and pathways, kept here so they outlast the drawer (History,
  // Analyses) and are remembered in the investigation; `drawerKey` starts it anew from them.
  const [drawerView, setDrawerView] = useState<DrawerView | null>(null)
  const placeTarget = (() => {
    const id = menu ? (menu.target.kind === 'node' || menu.target.kind === 'group' ? menu.target.id : null) : palette ? selection?.id : null
    const node = canvas.nodes.find((n) => n.id === id)
    return id && (node ? node.kind !== 'species' : canvas.groups.some((g) => g.id === id)) ? id : null
  })()
  const profileOpen = drawerView?.profile_id ?? null
  useEffect(() => {
    if (!placeTarget) return
    let current = true
    const labels = pathwayLabels(canvas)
    const branches = new Map(canvas.branches.map((b) => [b.id, b]))
    api
      .energyProfiles()
      .then(async (found) => {
        const profile = found.find((p) => p.id === profileOpen) ?? found[0]
        const asked = profile?.paths ?? []
        const places = asked.length
          ? await api.pathwayPlacements(
              asked.map((p) => ({ path: p.ids, branch_id: p.branch_id })),
              placeTarget,
            )
          : []
        const entries = places.flatMap((place, at): PlaceEntry[] => {
          const ids = asked[at].ids
          const name = pathwayLegend(canvas, branches, labels, ids, asked[at].branch_id, at).name
          const where = { at, why: null }
          if (!place.after && !place.before)
            return [{ label: `Add to ${name}`, side: null, at, why: place.why ?? 'It does not fit' }]
          return [
            place.after && { ...where, label: `After ${labels.get(ids.at(-1)!)} in ${name}`, side: 'after' as const },
            place.before && { ...where, label: `Before ${labels.get(ids[0])} in ${name}`, side: 'before' as const },
          ].filter((entry) => !!entry)
        })
        if (current) setPlacing({ id: placeTarget, profile: profile?.id ?? null, entries })
      })
      .catch(() => current && setPlacing({ id: placeTarget, profile: null, entries: [] }))
    return () => {
      current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- when the menu opens on a record, not on every canvas change
  }, [placeTarget, profileOpen])
  const [drawerKey, setDrawerKey] = useState(0)
  // D105: counts the investigations shown; the view is restored once for each, and saved only
  // after that, so the defaults shown while it loads never overwrite what was remembered.
  const [shown, setShown] = useState(0)
  // The investigation shown whose view has been restored: until then the canvas and the drawer
  // are not drawn, so nothing clicked or chosen before the saved view arrives is overwritten
  // by it (a slow answer used to close the drawer just opened and drop its new pathway).
  const [viewRestored, setViewRestored] = useState(0)
  // The canvas and the drawer are drawn once the saved view and the canvas are both in.
  const workReady = viewRestored === shown && canvasIn
  const restored = useRef<number | null>(null)
  // What was saved last; null until the restored view has been seen, which is not saved again.
  // Opening an investigation must not change its database (D71: nothing new to sync).
  const lastSaved = useRef<string | null>(null)
  const [sharing, setSharing] = useState<'ask' | 'saving' | null>(null)
  const [shareError, setShareError] = useState<string | null>(null)
  // D310, A225: ticked each time the dialog opens, never remembered.
  const [shareOrigins, setShareOrigins] = useState(true)
  const resizing = useRef<{ x: number; width: number } | null>(null)

  // D105: open on what the investigation showed when it was last used. Records deleted since
  // are left out by the backend; a level or type no longer offered falls back as usual.
  const shownFolder = investigation?.folder ?? null
  useEffect(() => {
    restored.current = null
    if (!shownFolder) return
    const version = identityVersion.current
    let current = true
    const done = (seen: string | null) => {
      if (!current || version !== identityVersion.current) return
      restored.current = shown
      lastSaved.current = seen
      setViewRestored(shown)
    }
    api.viewState().then((saved) => {
      if (!current || version !== identityVersion.current) return
      setEnergyLevel(saved.level)
      setEnergyType(saved.energy_type ?? 'G')
      setReferenceId(saved.reference_id)
      setEdgeEnergies(saved.edge_energies)
      setFilters(saved.filters)
      setExpanded(new Set(saved.expanded))
      setCanvasId(saved.canvas ?? null)
      setDrawerOpen(saved.drawer.open)
      setDrawerView({ tab: saved.drawer.tab, profile_id: saved.drawer.profile_id })
      setDrawerKey((k) => k + 1)
      done(null)
    }, () => done(''))
    return () => {
      current = false
    }
  }, [shownFolder, shown])

  // D105: every change to these is remembered at once, one save after the other.
  const saving = useRef<Promise<unknown>>(Promise.resolve())
  useEffect(() => {
    if (!shownFolder || restored.current !== shown || !drawerView) return
    const state: ViewState = {
      level: energyLevel,
      energy_type: energyType,
      reference_id: referenceId,
      edge_energies: edgeEnergies,
      filters,
      expanded: [...expanded],
      canvas: canvasId,
      drawer: { open: drawerOpen, ...drawerView },
    }
    const text = JSON.stringify(state)
    if (lastSaved.current === null || lastSaved.current === text) {
      lastSaved.current = text
      return
    }
    lastSaved.current = text
    const version = identityVersion.current
    saving.current = saving.current.then(() => {
      if (version === identityVersion.current) return api.saveViewState(state)
    }).catch(() => undefined)
  }, [shownFolder, shown, energyLevel, energyType, referenceId, edgeEnergies, filters, expanded, canvasId, drawerOpen, drawerView])

  // The energy view's choice as last rendered (set by the effect that fetches it, below).
  const viewChoice = useRef<{
    levelKey: string | null
    shownType: EnergyType
    referenceId: string | null
    bsse: boolean
  }>({ levelKey: null, shownType: 'G', referenceId: null, bsse: false })
  const viewFetched = useRef(0)
  const loadView = useCallback(() => {
    const { levelKey, shownType, referenceId, bsse } = viewChoice.current
    const n = ++viewFetched.current // an answer still coming for another choice is dropped
    const version = identityVersion.current
    if (!levelKey) return
    api.energyView(levelKey, shownType, referenceId, bsse).then(
      (found) => n === viewFetched.current && version === identityVersion.current && setEnergyView(found),
      (err: unknown) => n === viewFetched.current && version === identityVersion.current && setError(errorText(err)),
    )
  }, [])

  // Answers to earlier fetches can arrive after later ones (slow runners, a large import); only
  // the latest is shown, or a stale canvas without a just-created node would drop its inspector.
  const fetched = useRef(0)
  // Cards moved here that a canvas fetched before their save was in would put back.
  const savedPositions = useRef(new SavedPositions())
  const fetchRecords = useCallback(() => {
    if (!investigation) return
    const n = ++fetched.current
    const version = identityVersion.current
    const latest =
      <T,>(set: (value: T) => void) =>
      (value: T) => {
        if (n === fetched.current && version === identityVersion.current) set(value)
      }
    const failed = (err: unknown) => n === fetched.current && version === identityVersion.current && setError(errorText(err))
    api.canvas().then(
      latest((found: Canvas) => {
        setCanvas(savedPositions.current.apply(found, n))
        setCanvasIn(true)
      }),
      (err: unknown) => {
        failed(err)
        // The error is shown; the work area is drawn with what there is rather than left blank.
        if (n === fetched.current && version === identityVersion.current) setCanvasIn(true)
      },
    )
    api.energyOptions().then(latest(setEnergyOptions), failed)
    // The energy view is fetched beside them, not after the options arrive: with the level
    // unchanged, fetching it again then would only repeat this (the first answer was dropped).
    loadView()
  }, [investigation, loadView])

  const reload = () => {
    fetchRecords()
    setRefreshKey((k) => k + 1)
  }

  // The history is only fetched while it is shown, again whenever the canvas was fetched anew.
  useEffect(() => {
    if (!investigation || view !== 'history') return
    let current = true
    const version = identityVersion.current
    api.history(undefined, historyAsked).then(
      (found) => current && version === identityVersion.current && setHistory(found),
      (err: unknown) => current && version === identityVersion.current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [investigation, view, canvas, historyAsked])

  /** fresh: the investigation was closed in between (to resolve a sync conflict), so it is
   * shown anew even if it is the one this render still has. */
  const resetInvestigation = (inv: Investigation | null) => {
    // The Inspect window and the scan editor also work from the start page: only those opened
    // in an investigation close with it.
    if (identity.current) {
      setInspecting(null)
      setScanEditing(null)
    }
    identity.current = inv?.folder ?? null
    identityVersion.current += 1
    setInvestigationIdentity(identity.current)
    fetched.current += 1
    savedPositions.current.clear()
    viewFetched.current += 1
    restored.current = null
    lastSaved.current = null
    setEnergyView(null)
    setCanvasId(null)
    setDrawerPaths([])
    setDrawerReference(null)
    setImportRequest(null)
    setBatchFolder(null)
    setRemoteFiles(null)
    setRemoteBatch(null)
    setEditingNode(null)
    setIrcNode(null)
    setRefineNode(null)
    setConformerNode(null)
    setSinglePoint(null)
    setNodeMerge(null)
    setArchiving(null)
    setArchiveOffer(null)
    setNoteEditing(null)
    setOrdering(null)
    setBuilding(false)
    setMerging(null)
    // Not on closing: a discarded playground is closed before its dialog has the answer.
    if (inv) setDiscarding(null)
    setMenu(null)
    setPalette(false)
    setPlacing(null)
    setAsked(null)
    setTidied(null)
    setSubDialog(null)
    setBoxEnd(null)
    setUndoing(null)
    setOpenAnalysis(null)
    setSharing(null)
    setShowBases(false)
    setShowSettings(false)
    setShowJobs(false)
    setShowLocalJobs(false)
    setLinking(false)
    setConflict(null)
    setCanvas(EMPTY_CANVAS)
    setCanvasIn(false)
    setHistory([])
    setHistoryAsked(HISTORY_PAGE)
    setEnergyOptions(null)
    setEnergyLevel(null)
    setReferenceId(null)
    choose(null)
    setFilters(NO_FILTERS)
    setExpanded(new Set())
    setDrawerOpen(false)
    setDrawerView(null)
    setDrawerKey((k) => k + 1)
    setInvestigation(inv)
    setShown((n) => n + 1)
    setView('canvas')
    api.settings().then(setSettings, () => undefined)
  }

  const closed = () => {
    resetInvestigation(null)
    setSync(null)
    setError(null)
    setNotice(null)
  }

  const opened = (inv: Investigation, fresh = false) => {
    if (inv.sync) setSync(inv.sync)
    else if (!inv.linked) setSync(null)
    // Opened, but the pull did not get through (FR-SYNC-04): say why.
    const syncProblem =
      inv.sync && (SYNC_PROBLEMS.includes(inv.sync.state) || inv.sync.size_warning) ? syncMessage(inv.sync) : null
    // Opening the investigation already shown keeps the canvas and selection: resetting them when
    // the answer arrives would drop whatever was clicked in the meantime.
    if (!fresh && identity.current === inv.folder) {
      setError(null)
      setNotice(syncProblem)
      setView('canvas')
      return
    }
    resetInvestigation(inv)
    setError(null)
    setNotice(syncProblem)
  }

  /** D91: the live link follows a switch made on the server, so it can show the investigation a
   * request opened before that request answers, which moves `identityVersion` on. The answer
   * still stands when its investigation is the one shown (it carries what only it knows, such as
   * the pull's sync state), and not when another one was opened meanwhile. */
  const answerStands = (version: number, inv: Investigation) =>
    version === identityVersion.current || identity.current === inv.folder

  // On start, the investigation the backend has open, if any. Declared after `opened` and
  // `closed`, which it calls.
  useEffect(() => {
    api.currentInvestigation().then(
      (inv) => {
        if (identity.current !== undefined) return
        if (inv) opened(inv)
        else closed()
      },
      (err: unknown) => {
        if (identity.current !== undefined) return
        closed()
        setError(`Backend not reachable: ${errorText(err)}`)
      },
    )
  }, [])

  // D91: changes Claude (or another tab) makes show at once; Claude's deletes wait for an answer.
  // D159: the investigation's thermochemistry is in the settings, so they are read again too.
  const { requests: claudeRequests, commands: pageCommands } = useLive(investigation === undefined ? undefined : investigation?.folder ?? null, async (folder) => {
    // Shut down closes the investigation before it pushes and stops: stay in its dialog until
    // then, so the tab does not show the start page with its own Shut down button meanwhile.
    if (isShuttingDown()) return
    if (identity.current !== folder) {
      // Do not load records until their identity and remembered view have been reset together.
      const version = identityVersion.current
      const inv = await api.currentInvestigation()
      if (version !== identityVersion.current) return
      if (inv) opened(inv)
      else closed()
    } else {
      reload()
      api.settings().then(setSettings, () => undefined)
    }
  }, () => {
    // D227: Claude made or changed a saved energy profile. The drawer reads them when it
    // starts, so it starts anew: the profile open in it stays open, as it is saved now.
    setDrawerKey((k) => k + 1)
  })

  // D115: a scan path that came back from its cloud session becomes a node by itself.
  const pathImported = (label: string, _nodeId: string, onEdge: boolean) => {
    reload()
    setNotice(
      onEdge
        ? `Scan path imported as “${label}”, shown as a chip on its edge (it can be undone in History).`
        : `Scan path imported as “${label}”, between its two ends (it can be undone in History).`,
    )
  }
  useScanPathImports(investigation?.folder ?? null, investigation?.linked ?? false, pathImported, (job, message) =>
    setNotice(`The scan path “${job.name}” could not be imported: ${message} (Cloud jobs)`),
  )

  // D213: a refine run on this computer is imported onto its node when it is done.
  /** D318: a conformer search's crest_conformers.xyz in the CREST import preview (FR-IMP-10). */
  const openEnsemble = (text: string, label: string, method: string, charge: number, multiplicity: number) => {
    const file = new File([text], `${label || 'node'} CREST.xyz`, { type: 'chemical/x-xyz' })
    setView('canvas')
    setImportRequest({ targetId: null, files: [file], position: null, ensemble: { method, charge, multiplicity } })
  }

  const localImported = (job: LocalJob) => {
    reload()
    if (job.awaiting_choice && !job.imported) {
      // D260: its result would replace the node's geometry at its level: the user picks.
      setNotice(
        `The ${job.level} refine of “${job.node_label}” is done. Its result can replace the node’s ${job.replace_offer?.level_label ?? ''} geometry or go to a derived node: choose in Local jobs.`,
      )
      return
    }
    const where = job.imported?.derived ? 'a node derived from' : ''
    if (job.kind === 'ts_guess') {
      // D238: a TS guess comes in as a new TS node between its two ends.
      setNotice(
        `The TS guess between “${job.ts_guess?.start_label ?? job.node_label}” and “${job.ts_guess?.end_label ?? ''}” is done and imported as a new TS node between them${job.imported?.corrected_node_id ? ', with its PBE-corrected guess below it' : ''} (it can be undone in History).` +
          (tsCheckText(job) ? ` ${tsCheckText(job)}` : ''),
      )
      return
    }
    if (job.kind === 'single_point') {
      // D240: a single point comes in as a calculation on its node.
      const energy = job.result?.energy
      setNotice(
        `The ${job.level} single point of “${job.node_label}” is done and added to ${where ? `${where} ` : ''}it${energy != null ? ` (E ${energy.toFixed(6)} Eh)` : ''} (it can be undone in History).`,
      )
      return
    }
    if (job.scan) {
      // D218: a scan comes in as a node of its own.
      setNotice(
        `The ${job.level} ${job.scan.grid ? 'grid scan' : 'scan'} of “${job.node_label}” is done and imported as a node of its own beside it (it can be undone in History).` +
          (scanText(job) ? ` ${scanText(job)}` : ''),
      )
      return
    }
    setNotice(
      `The ${job.level} ${job.transition ? 'TS search' : 'refine'} of “${job.node_label}” is done and imported onto ${where ? `${where} ` : ''}it${job.imported?.replaced ? `, replacing its ${job.level} geometry` : ''} (it can be undone in History).` +
        (tsCheckText(job) ? ` ${tsCheckText(job)}` : ''),
    )
  }
  const localJobs = useLocalJobs(investigation?.folder ?? null, localImported, (job, message) =>
    setNotice(
      `The ${job.level} ${job.kind === 'single_point' ? 'single point' : 'refine'} of “${job.node_label}” could not be imported: ${message} (Local jobs)`,
    ),
  )
  const runningLocal = localJobs.jobs.filter((job) => job.active).length

  // The chosen level, or else the first with G (D32: free energy preferred), or else the first.
  const levelOption =
    energyOptions?.levels.find((l) => l.key === energyLevel) ??
    energyOptions?.levels.find((l) => l.types.includes('G')) ??
    energyOptions?.levels[0] ??
    null
  const shownType: EnergyType = levelOption
    ? levelOption.types.includes(energyType)
      ? energyType
      : levelOption.types.includes('G')
        ? 'G'
        : levelOption.types[0]
    : energyType
  const levelKey = levelOption?.key ?? null
  const bsse = withBsse && !!levelOption?.bsse
  const levelLabel = levelOption ? levelOption.label + (bsse ? ' with BSSE' : '') : ''
  // Only a view that matches the current selection is shown (INV-5).
  const shownView =
    energyView &&
    levelKey &&
    energyView.level === levelKey &&
    energyView.type === shownType &&
    !!energyView.bsse === bsse
      ? energyView
      : null

  // Fetched when the choice changes, and by `fetchRecords` after every change to the records.
  // Only the answer to the latest request is shown.
  useEffect(() => {
    viewChoice.current = { levelKey, shownType, referenceId, bsse }
    loadView()
  }, [levelKey, shownType, referenceId, bsse, loadView])

  // After the effect above, so a newly opened investigation never asks for the last one's level.
  useEffect(fetchRecords, [fetchRecords])

  // D91: what this tab shows, for Claude's get_selection ("this node"). The tab used last wins.
  const groupIds = useMemo(() => new Set(canvas.groups.map((g) => g.id)), [canvas.groups])
  // A free species is kept off the canvas (D69), so the Refine and Single point dialogs look there too.
  const nodeOrSpecies = (id: string) =>
    canvas.nodes.find((n) => n.id === id) ?? canvas.species.find((n) => n.id === id)
  useEffect(() => {
    if (!investigation) return
    const many = multi.length >= 2
    const report = {
      nodes: many ? multi.filter((id) => !groupIds.has(id)) : selection?.kind === 'node' ? [selection.id] : [],
      groups: many ? multi.filter((id) => groupIds.has(id)) : selection?.kind === 'group' ? [selection.id] : [],
      transitions: !many && selection?.kind === 'edge' ? [selection.id] : [],
      branch_id: !many && selection?.kind === 'branch' ? selection.id : null,
      view,
      level: levelKey,
      energy_type: levelKey ? shownType : null,
      reference_id: referenceId,
    }
    const send = () => void api.reportSelection(report).catch(() => undefined)
    const timer = setTimeout(send, 150)
    window.addEventListener('focus', send)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('focus', send)
    }
  }, [investigation, selection, multi, groupIds, view, levelKey, shownType, referenceId])

  // Stable between renders, so the canvas only rebuilds its nodes when energies change.
  const canvasEnergy: CanvasEnergy = useMemo(
    () => ({ view: shownView, type: shownType, showEdges: edgeEnergies, referenceId, settings }),
    [shownView, shownType, edgeEnergies, referenceId, settings],
  )

  const openFailed = (folder: string, again?: LockPrompt['again']) => (err: unknown) => {
    if (err instanceof ApiError && err.lock) {
      setLockPrompt({ folder, host: err.lock.host, openedAt: err.lock.opened_at, canForce: err.lock.can_force, again })
    } else if (err instanceof ApiError && err.syncConflict) {
      setConflict(err.syncConflict)
    } else if (err instanceof ApiError && err.needsUpgrade) {
      setUpgrade({ folder, again })
    } else {
      setError(errorText(err))
    }
  }

  const openFolder = (folder: string, force = false, upgradeConfirmed = false) => {
    setPicker(null)
    setLockPrompt(null)
    setUpgrade(null)
    const version = identityVersion.current
    api.openInvestigation(folder, force, upgradeConfirmed).then(
      (inv) => answerStands(version, inv) && opened(inv),
      openFailed(folder),
    )
  }

  // D235: make a playground of the investigation in `folder` and open it. A refusal the open
  // dialogs answer (open elsewhere, an upgrade, a sync conflict) closes the New playground dialog
  // and asks there, making the playground again on the answer; any other is the dialog's to show.
  // `name` null takes the next "Playground N"; `alone` (D235i) turns Work on its own on there;
  // `then` (D263a) is told the playground once it is open.
  const makePlayground = (
    folder: string,
    name: string | null,
    force = false,
    upgradeConfirmed = false,
    alone?: { job_limit: number; cloud: boolean; saga_jobs?: boolean },
    then?: (made: Investigation) => void,
  ): Promise<void> => {
    setLockPrompt(null)
    setUpgrade(null)
    const version = identityVersion.current
    return api.createPlayground(folder, name, force, upgradeConfirmed, alone).then(
      (inv) => {
        setPlaygroundFor(null)
        if (!answerStands(version, inv)) return
        // Shown anew, unless the live link showed it already.
        opened(inv, version === identityVersion.current)
        if (inv.notice) setNotice(inv.notice)
        then?.(inv)
      },
      (err: unknown) => {
        if (err instanceof ApiError && (err.lock || err.needsUpgrade || err.syncConflict)) {
          setPlaygroundFor(null)
          openFailed(folder, (f, u) => void makePlayground(folder, name, f, u, alone, then).catch(openFailed(folder)))(err)
          return
        }
        throw err
      },
    )
  }

  // D235h: Merge… closes what is open, opens the playground's original (as Open does: pulled
  // first, the lock and upgrade prompts asking again) and shows the review over it.
  const startMerge = (folder: string, force = false, upgradeConfirmed = false) => {
    setLockPrompt(null)
    setUpgrade(null)
    setError(null)
    const version = identityVersion.current
    api.startMerge(folder, force, upgradeConfirmed).then(
      (inv) => {
        // The live link may have shown the original already (it follows the switch); the
        // review is shown either way.
        if (answerStands(version, inv)) opened(inv, version === identityVersion.current)
        setMerging({ folder, review: inv.review })
      },
      (err: unknown) => openFailed(folder, (f, u) => startMerge(folder, f, u))(err),
    )
  }

  const merged = (result: MergeResult) => {
    const name = merging?.review.playground.name ?? 'the playground'
    setMerging(null)
    const { added, changed, removed } = result.counts
    setNotice(
      `Merged ${name}: ${added} added, ${changed} changed, ${removed} removed.` +
        (result.backup ? ` A copy from before is in backups as ${result.backup}.` : '') +
        (result.saga_jobs?.notice ? ` ${result.saga_jobs.notice}` : ''),
    )
  }

  // D235j: a playground's merge undone from its history entry.
  const mergeUndone = (result: MergeUndo) => {
    setUndoing(null)
    reload()
    setNotice(
      `Undid the merge of ${result.name}.` +
        (result.playground_back ? ` ${result.name} can be changed and merged again.` : '') +
        ((result.saga_back ?? 0) > 0
          ? ` ${result.saga_back} Saga job${result.saga_back === 1 ? '' : 's'} moved back to ${result.name}.`
          : '') +
        (result.backup ? ` A copy from before is in backups as ${result.backup}.` : ''),
    )
  }

  // D235g: a playground discarded (from its band, closing it, or from the start page).
  const discarded = (fromBand: boolean) => {
    setDiscarding(null)
    if (fromBand) closed()
    else api.playgrounds().then(setPlaygroundRows, () => undefined)
  }

  // D236: a playground made its own investigation, which is now open (from its band or its row).
  // The dialog stays over the page until the answer arrives, so nothing else was opened meanwhile.
  const detached = (inv: Investigation & { notice: string | null }) => {
    setDetaching(null)
    opened(inv, true)
    if (inv.notice) setNotice(inv.notice)
  }
  const detachDialog = detaching && (
    <DetachPlaygroundDialog
      folder={detaching}
      onCancel={() => setDetaching(null)}
      onDetached={detached}
    />
  )

  // D235: the start page lists each recent folder's playgrounds; read again when it shows and
  // whenever the recent list changes.
  useEffect(() => {
    if (investigation !== null) return
    let current = true
    api.playgrounds().then(
      (rows) => current && setPlaygroundRows(rows),
      () => current && setPlaygroundRows({}),
    )
    return () => {
      current = false
    }
  }, [investigation, settings?.recent])

  const cloneInto = (url: string, folder: string) => {
    setCloning(null)
    setNotice(null)
    setError(null)
    const version = identityVersion.current
    api.cloneInvestigation(url, folder).then(
      (inv) => answerStands(version, inv) && opened(inv),
      openFailed(folder),
    )
  }

  const syncNow = () => {
    if (!investigation) return
    setSyncing(true)
    api.syncNow().then(
      (status) => {
        setSyncing(false)
        setSync(status)
        if (status.state === 'diverged') setConflict({ ...status, folder: investigation.folder })
        else if (SYNC_PROBLEMS.includes(status.state)) setError(syncMessage(status))
        else setNotice(syncMessage(status))
      },
      (err: unknown) => {
        setSyncing(false)
        setError(errorText(err))
      },
    )
  }

  const keepCopy = (keep: 'this' | 'github') => {
    if (!conflict) return
    const folder = conflict.folder
    // The backend closes the investigation to resolve; it is opened again afterwards.
    if (investigation && investigation.folder === folder) closed()
    api.resolveSync(folder, keep).then(
      () => {
        setConflict(null)
        api.openInvestigation(folder).then((inv) => opened(inv, true), openFailed(folder))
      },
      (err: unknown) => {
        setConflict(null)
        setError(errorText(err))
      },
    )
  }

  /** Closing the folder dialog, or moving on in it: forget the last try to create. */
  const clearCreate = () => {
    createAttempt.current += 1
    setCreating(false)
    setCreateProblem(null)
  }
  const closePicker = () => {
    clearCreate()
    buildAfterCreate.current = false
    setPicker(null)
  }

  const createAt = (folder: string, name: string) => {
    const version = identityVersion.current
    const attempt = ++createAttempt.current
    setCreating(true)
    setCreateProblem(null)
    api.createInvestigation(folder, name).then(
      (inv) => {
        const build = attempt === createAttempt.current && buildAfterCreate.current
        if (attempt === createAttempt.current) closePicker()
        // The live update may open the new investigation before this answer arrives; its
        // build dialog (D263a) is still wanted then.
        if (!answerStands(version, inv)) return
        opened(inv)
        if (build) setBuilding(true)
      },
      async (err: unknown) => {
        // A folder that holds an investigation already can be opened instead.
        const exists = await api.folders(folder).then(
          (found) => found.is_investigation,
          () => false,
        )
        if (attempt !== createAttempt.current) return setError(errorText(err))
        setCreating(false)
        setCreateProblem({ message: errorText(err), existing: exists ? folder : null })
      },
    )
  }

  // D263a, FR-PANEL-09: the start dialog accepted. An investigation gets a playground first,
  // opened with Work on its own on at the build's limit; then (or at once in a playground) the
  // Claude panel is shown and starts the build.
  const startBuild = async (run: BuildRun) => {
    if (!investigation) return
    const start = (folder: string) => {
      setBuildRun({ ...run, folder })
      setSideTab('claude')
    }
    if (investigation.playground) {
      setBuilding(false)
      start(investigation.folder)
      return
    }
    await makePlayground(investigation.folder, null, false, false, { job_limit: run.jobLimit, cloud: run.cloud }, (made) =>
      start(made.folder),
    )
    setBuilding(false)
  }

  const close = () => {
    const folder = investigation?.folder
    const version = identityVersion.current
    api.closeInvestigation().then((status) => {
      if (version !== identityVersion.current && identity.current !== null) return
      if (version === identityVersion.current) closed()
      // Closing pushes a linked investigation (FR-SYNC-05).
      if (status && folder && status.state === 'diverged') setConflict({ ...status, folder })
      else if (status && SYNC_PROBLEMS.includes(status.state)) setError(syncMessage(status))
    }, (err: unknown) => setError(errorText(err)))
  }

  // D193: the open canvas, while its box exists; and showing a record means opening its canvas
  // unless the open one already draws it (on itself or in a box expanded here).
  const subs = subsOf(canvas)
  const openCanvas = canvasId !== null && subs.some((s) => s.id === canvasId) ? canvasId : null
  const reveal = (id: string) => {
    const on = canvasOf(canvas, id)
    if (on !== undefined && !visibleCanvases(subs, openCanvas, expanded).has(on)) setCanvasId(on)
  }

  // A stub at the rim of an open box: open the canvas its record is on, and select it.
  const openRecord = (id: string) => {
    const on = canvasOf(canvas, id)
    if (on === undefined) return
    setCanvasId(on)
    const kind = canvas.groups.some((g) => g.id === id) ? 'group' : subs.some((b) => b.id === id) ? 'sub' : 'node'
    choose({ kind, id })
    focusOn(id)
  }

  const selectNode = (id: string, centre = false) => {
    setNotice(null)
    choose({ kind: 'node', id })
    setView('canvas')
    // A free species is not on the canvas, so there is nothing to centre (D69).
    const onCanvas = canvas.nodes.find((n) => n.id === id)
    if (onCanvas) reveal(onCanvas.group_id ?? id)
    if (centre && onCanvas) focusOn(onCanvas.group_id ?? id)
  }

  const addSpecies = () =>
    api.createNode({ kind: 'species', label: `Species ${canvas.species.length + 1}` }).then(
      (node) => {
        reload()
        choose({ kind: 'node', id: node.id })
        setView('canvas')
      },
      (err: unknown) => setError(errorText(err)),
    )

  const addNode = (position?: { x: number; y: number }) => {
    // D193: on the canvas open, right of what it holds.
    const spot = position ?? {
      x: canvas.nodes.filter((n) => (n.canvas_id ?? null) === openCanvas).reduce((max, n) => Math.max(max, n.pos_x), -220) + 220,
      y: 0,
    }
    api.createNode({ pos_x: spot.x, pos_y: spot.y, canvas_id: openCanvas }).then(
      (node) => {
        reload()
        choose({ kind: 'node', id: node.id })
        setView('canvas')
        if (!position) focusOn(node.id)
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  const nextImport = () =>
    setImportRequest((current) => {
      // The Inspect window's copy is no longer needed once its import is done or cancelled.
      if (current?.inspection) void api.closeInspection(current.inspection.id)
      return current && current.files.length > 1
        ? {
            ...current,
            files: current.files.slice(1),
            position: current.position && { x: current.position.x, y: current.position.y + 90 },
          }
        : null
    })

  const changed = (node: Node, message?: string) => {
    setNotice(message ?? null)
    choose({ kind: 'node', id: node.id })
    reload()
  }
  // The node the inspector shows, read when a save answers, which may be after another click.
  const inspected = useRef<string | null>(null)
  useEffect(() => {
    inspected.current = multi.length < 2 && selection?.kind === 'node' ? selection.id : null
  })
  // A field saved in the inspector selects nothing; a node derived by it is selected only while
  // the edited one still is (D323d).
  const savedInInspector = (edited: string, node: Node, message?: string) => {
    setNotice(message ?? null)
    if (node.id !== edited && inspected.current === edited) choose({ kind: 'node', id: node.id })
    reload()
  }

  const savePositions = (positions: Record<string, { x: number; y: number }>) => {
    // Shown at once; saved in the background. Positions are layout, not history. The answer is
    // what went wrong with the save, if anything, for the one who waits for it (D226).
    setCanvas((current) => withPositions(current, positions))
    const settled = savedPositions.current.record(positions)
    return api.savePositions(positions).then(
      () => {
        settled(true, fetched.current)
        return null
      },
      (err: unknown) => {
        settled(false, fetched.current)
        setError(errorText(err))
        return errorText(err)
      },
    )
  }

  // D199: the last Tidy's earlier positions, for its one-step Undo tidy, while its canvas is the
  // one open. Positions are not in the history, so History cannot put them back. D207: with the
  // arrow sides a springs Tidy turned (those are in the history, as any change of sides).
  const [tidied, setTidied] = useState<{
    folder: string | null
    canvas: string | null
    before: Positions
    sides: Record<string, TransitionSides>
  } | null>(null)
  const tidyUndo = tidied && tidied.folder === shownFolder && tidied.canvas === openCanvas ? tidied : null
  const saveSides = (sides: Record<string, TransitionSides>) => {
    if (!Object.keys(sides).length) return Promise.resolve(null)
    // Shown at once, like positions; saved one transition at a time.
    setCanvas((current) => ({
      ...current,
      transitions: current.transitions.map((t) => (sides[t.id] ? { ...t, ...sides[t.id] } : t)),
    }))
    return Promise.all(Object.entries(sides).map(([id, s]) => api.updateTransition(id, s))).then(
      () => null,
      (err: unknown) => {
        setError(errorText(err))
        reload()
        return errorText(err)
      },
    )
  }
  // Claude is answered once the layout is saved, so what it reads next is what the page shows.
  const saveLayout = async (positions: Positions, sides: Record<string, TransitionSides>) => {
    const failed = (await Promise.all([savePositions(positions), saveSides(sides)])).find((error) => error !== null)
    if (failed) throw new Error(failed)
  }
  // D226: what Claude asked the canvas for (a Tidy, an image) waits here for how it went.
  const canvasAsked = useRef<{ done: (result: PageResult) => void; failed: (message: string) => void } | null>(null)
  const askCanvas = (action: string) =>
    new Promise<PageResult>((resolve, reject) => {
      canvasAsked.current?.failed('Something else was asked of the canvas')
      canvasAsked.current = { done: resolve, failed: (message) => reject(new Error(message)) }
      ask('canvas', action)
    })
  const canvasImage = (name: string, url: string) => {
    canvasAsked.current?.done({ name, url })
    canvasAsked.current = null
  }
  // The same for the profile figure, made by the drawer.
  const figureAsked = useRef<((figure: { name: string; blob: Blob } | { error: string }) => void) | null>(null)
  const tidy = (before: Positions, after: Positions, sides?: TidySides) => {
    const waiting = canvasAsked.current
    canvasAsked.current = null
    if (!Object.keys(after).length && !Object.keys(sides?.after ?? {}).length) {
      setNotice('Already tidy: nothing to move.')
      waiting?.done({ moved: 0, note: 'Already tidy: nothing to move.' })
      return
    }
    setNotice(null)
    const saved = saveLayout(after, sides?.after ?? {})
    setTidied({ folder: shownFolder, canvas: openCanvas, before, sides: sides?.before ?? {} })
    const moved = { moved: Object.keys(after).length, arrows_turned: Object.keys(sides?.after ?? {}).length }
    void saved.then(
      () => waiting?.done(moved),
      (err: unknown) => waiting?.failed(errorText(err)),
    )
  }
  const canvasError = (message: string) => {
    setError(message)
    canvasAsked.current?.failed(message)
    canvasAsked.current = null
  }
  const undoTidy = () => {
    if (!tidyUndo) return Promise.resolve()
    // Records deleted since the tidy are left out.
    const known = new Set([...canvas.nodes, ...canvas.groups, ...subs].map((r) => r.id))
    const edges = new Set(canvas.transitions.map((t) => t.id))
    const saved = saveLayout(
      Object.fromEntries(Object.entries(tidyUndo.before).filter(([id]) => known.has(id))),
      Object.fromEntries(Object.entries(tidyUndo.sides).filter(([id]) => edges.has(id))),
    )
    setTidied(null)
    return saved
  }
  // D207: the springs layout (ELK), loaded when first used, with the arrow room from the
  // settings (D209).
  const arrowRoom = settings?.tidy_arrow_room
  const springLayout = useCallback(
    async (boxes: TidyBox[], links: TidyLink[], inPlace: boolean) =>
      (await import('./elkTidy')).springTidy(boxes, links, inPlace, arrowRoom),
    [arrowRoom],
  )
  // Moving a card by hand ends what Undo tidy would put back.
  const dragged = (positions: Record<string, { x: number; y: number }>) => {
    setTidied(null)
    savePositions(positions)
  }

  const setGroupLayout = useCallback((id: string, layout: GroupLayout) => {
    // Shown at once; saved in the background, like positions (A21).
    setCanvas((current) => ({ ...current, groups: current.groups.map((g) => (g.id === id ? { ...g, layout } : g)) }))
    api.updateGroup(id, { layout }).catch((err: unknown) => setError(errorText(err)))
  }, [])

  const orderGroup = useCallback((id: string) => setOrdering(id), [])

  const openNote = useCallback((noteId: string) => setNoteEditing({ noteId }), [])
  // Shown at once and saved in the background; nothing else on the canvas changes with it.
  const layoutNote = useCallback(
    (noteId: string, layout: Partial<NoteLayout>) => {
      const placeNote = (note: Partial<Note>) =>
        setCanvas((current) => ({
          ...current,
          notes: current.notes.map((n) => (n.id === noteId ? { ...n, ...note } : n)),
        }))
      placeNote(layout)
      api.updateNote(noteId, layout).then(placeNote, (err: unknown) => {
        setError(errorText(err))
        fetchRecords()
      })
    },
    [fetchRecords],
  )

  const toggleGroup = useCallback((id: string) => {
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])

  // D210: every group drawn on the open canvas (in it, or in a sub-investigation expanded on it)
  // expanded or collapsed at once, from the toolbar (it expands them while any is collapsed) or
  // the palette.
  const shownGroups = canvas.groups.filter((g) => visibleCanvases(subs, openCanvas, expanded).has(g.canvas_id ?? null))
  const groupsToOpen = shownGroups.some((g) => !expanded.has(g.id))
  const setGroupsOpen = (open: boolean) =>
    setExpanded((current) => {
      const next = new Set(current)
      for (const g of shownGroups) {
        if (open) next.add(g.id)
        else next.delete(g.id)
      }
      return next
    })
  const groupsItems: MenuItem[] = shownGroups.length
    ? [
        { label: 'Expand all groups', icon: 'group', disabled: !groupsToOpen, onSelect: () => setGroupsOpen(true) },
        {
          label: 'Collapse all groups',
          icon: 'group',
          disabled: shownGroups.every((g) => !expanded.has(g.id)),
          onSelect: () => setGroupsOpen(false),
        },
      ]
    : []

  const chooseMode = (next: ViewMode) => {
    setMode(next)
    try {
      localStorage.setItem('chembook3d.mode', next)
    } catch {
      // per-browser convenience only
    }
  }

  const saveSnapshot = () => {
    setSharing('saving')
    setShareError(null)
    // D128: the copy opens on what is shown here.
    const view = {
      mode,
      level: energyLevel,
      energy_type: energyType,
      edge_energies: edgeEnergies,
      filters,
      expanded: [...expanded],
      canvas: openCanvas,
      drawer: { open: drawerOpen, tab: drawerView?.tab ?? 'profile' },
    }
    api.exportSnapshot(drawerPaths, referenceId, view, drawerReference, shareOrigins).then(
      ({ blob, name }) => {
        downloadBlob(blob, name)
        setSharing(null)
        setNotice(`Saved “${name}”. It opens in a browser, offline, and cannot be edited.`)
      },
      (err: unknown) => {
        setSharing('ask')
        setShareError(errorText(err))
      },
    )
  }

  const labels = useMemo(
    () => new Map([...canvas.nodes, ...canvas.species].map((n) => [n.id, n.label])),
    [canvas.nodes, canvas.species],
  )
  const names = useMemo(() => recordNames(canvas), [canvas])

  const canvasSelection: Selection = selection && selection.kind !== 'branch' ? selection : null
  const multiNodes = multi.map((id) => canvas.nodes.find((n) => n.id === id)).filter((n): n is Node => !!n)
  const multiGroups = multi.map((id) => canvas.groups.find((g) => g.id === id)).filter((g): g is Group => !!g)
  const multiSubs = multi.map((id) => subs.find((b) => b.id === id)).filter((b): b is SubInvestigation => !!b)

  const editedNote = noteEditing && 'noteId' in noteEditing ? canvas.notes.find((n) => n.id === noteEditing.noteId) : null
  const notedNodeId = editedNote ? editedNote.node_id : noteEditing && 'nodeId' in noteEditing ? noteEditing.nodeId : null
  const notedNode = notedNodeId ? canvas.nodes.find((n) => n.id === notedNodeId) : undefined

  const dialogs = (
    <StericColourSetting value={stericColours}>
      {notedNode && (
        <NoteEditor
          note={editedNote ?? null}
          nodeId={notedNode.id}
          nodeLabel={nodeName(notedNode)}
          onClose={() => setNoteEditing(null)}
          onSaved={() => {
            setNoteEditing(null)
            reload()
          }}
        />
      )}
      {picker && (
        <FolderPicker
          mode={picker}
          onCancel={closePicker}
          onChoose={(folder, name) => (picker === 'open' ? openFolder(folder) : createAt(folder, name))}
          busy={creating}
          onEdit={clearCreate}
          problem={
            createProblem && (
              <>
                {createProblem.message}
                {createProblem.existing && (
                  <>
                    {' '}
                    <button
                      className="small"
                      onClick={() => {
                        closePicker()
                        openFolder(createProblem.existing!)
                      }}
                    >
                      Open it
                    </button>
                  </>
                )}
              </>
            )
          }
        />
      )}
      {cloning === 'address' && (
        <CloneDialog onCancel={() => setCloning(null)} onNext={(url, name) => setCloning({ url, name })} />
      )}
      {cloning && cloning !== 'address' && (
        <FolderPicker
          mode="create"
          title="Where to put the investigation"
          chooseLabel="Copy from GitHub"
          initialName={cloning.name}
          onCancel={() => setCloning(null)}
          onChoose={(folder) => cloneInto(cloning.url, folder)}
        />
      )}
      {linking && (
        <LinkDialog
          onCancel={() => setLinking(false)}
          onLinked={(status) => {
            setLinking(false)
            setSync(status)
            if (investigation) setInvestigation({ ...investigation, linked: true, sync: status })
            setNotice(syncMessage(status))
          }}
        />
      )}
      {conflict && <ConflictDialog conflict={conflict} onCancel={() => setConflict(null)} onKeep={keepCopy} />}
      {upgrade && (
        <UpgradeDialog
          folder={upgrade.folder}
          onCancel={() => setUpgrade(null)}
          onUpgrade={() => (upgrade.again ? upgrade.again(false, true) : openFolder(upgrade.folder, false, true))}
        />
      )}
      {ordering && canvas.groups.some((g) => g.id === ordering) && (
        <GroupOrderDialog
          group={canvas.groups.find((g) => g.id === ordering)!}
          nodes={canvas.nodes}
          onClose={() => setOrdering(null)}
          onChanged={fetchRecords}
        />
      )}
      {lockPrompt && (
        <Modal
          title="Investigation may be open elsewhere"
          onClose={() => setLockPrompt(null)}
          actions={
            <>
              <button onClick={() => setLockPrompt(null)}>Cancel</button>
              {lockPrompt.canForce !== false && (
                <button
                  className="danger"
                  onClick={() => (lockPrompt.again ? lockPrompt.again(true, false) : openFolder(lockPrompt.folder, true))}
                >
                  Open anyway
                </button>
              )}
            </>
          }
        >
          <p>
            <code>{lockPrompt.folder}</code> was opened on <strong>{lockPrompt.host ?? 'another computer'}</strong>
            {lockPrompt.openedAt && <> at {new Date(lockPrompt.openedAt + 'Z').toLocaleString()}</>} and has
            not been closed.
          </p>
          {lockPrompt.canForce === false ? (
            <p>Close the other Chembook3D instance before opening this investigation.</p>
          ) : (
            <p>
              If it is really open there, changes from both places can damage the database, especially in a
              synced folder. Open it anyway only if you are sure it is closed (for example after a crash).
            </p>
          )}
        </Modal>
      )}
      {showJobs && investigation && (
        <CloudJobsDialog
          linked={investigation.linked}
          onClose={() => setShowJobs(false)}
          onImported={pathImported}
          onSelectNode={(id) => {
            setView('canvas')
            selectNode(id, true)
          }}
          onOpenEnsemble={async (job) => {
            const text = await api.cloudEnsemble(job.id)
            const spec = job.conformer_search
            openEnsemble(text, job.node_label ?? job.name, spec?.level_label ?? 'GFN2-xTB', spec?.charge ?? 0, spec?.multiplicity ?? 1)
          }}
        />
      )}
      {archiving && investigation && (
        <ArchiveWindow
          servers={remote?.servers ?? []}
          serverId={archiving.server}
          runId={archiving.run}
          onClose={() => setArchiving(null)}
          onChanged={reload}
        />
      )}
      {showLocalJobs && investigation && (
        <LocalJobsDialog
          jobs={localJobs.jobs}
          onChanged={localJobs.refresh}
          onClose={() => setShowLocalJobs(false)}
          onImported={localImported}
          onSelectNode={(id) => {
            setView('canvas')
            selectNode(id, true)
          }}
          onInspect={(job) => inspect([{ path: `${job.node_label} · ${job.level}`, job: job.id }])}
          onOpenEnsemble={async (job) => {
            // D318: the search's ensemble goes to the CREST import preview, with the level it ran at
            const text = await api.localEnsemble(job.id)
            openEnsemble(text, job.node_label, job.conformer_search?.level_label ?? 'GFN2-xTB', job.charge, job.multiplicity)
          }}
          onSettings={() => {
            setShowLocalJobs(false)
            setSettingsSection('local')
            setShowSettings(true)
          }}
        />
      )}
      {singlePoint && investigation && (
        <SinglePointDialog
          nodes={singlePoint.map((id) => nodeOrSpecies(id)).filter((n): n is Node => !!n)}
          onClose={() => setSinglePoint(null)}
          onStarted={(jobs) => {
            localJobs.refresh()
            const what = jobs.length === 1 ? `A single point of “${jobs[0].node_label}”` : `${jobs.length} single points`
            setNotice(
              `${what} with ${jobs[0]?.level ?? ''} started on this computer${jobs.length > 1 ? ', one after another' : ''}; Local jobs shows how ${jobs.length === 1 ? 'it goes' : 'they go'}.`,
            )
          }}
          onSettings={() => {
            setSinglePoint(null)
            setSettingsSection('local')
            setShowSettings(true)
          }}
        />
      )}
      {nodeMerge && investigation && (
        <MergeNodesDialog
          key={nodeMerge.map((n) => n?.id).join('-')}
          nodes={nodeMerge}
          candidates={canvas.species}
          onClose={() => setNodeMerge(null)}
          onMerged={(into, done) => {
            choose({ kind: 'node', id: into.id })
            reload()
            setNotice(`“${done.from.label || 'Untitled node'}” is merged into “${nodeName(into)}”.`)
          }}
        />
      )}
      {refineNode && investigation && nodeOrSpecies(refineNode) && (
        <RefineDialog
          key={refineNode}
          node={nodeOrSpecies(refineNode)!}
          onClose={() => setRefineNode(null)}
          onStarted={(job) => {
            localJobs.refresh()
            setNotice(`Refining “${job.node_label}” with ${job.level} on this computer; Local jobs shows how it goes.`)
          }}
          onSettings={() => {
            setRefineNode(null)
            setSettingsSection('local')
            setShowSettings(true)
          }}
        />
      )}
      {conformerNode && investigation && nodeOrSpecies(conformerNode) && (
        <ConformerSearchDialog
          key={conformerNode}
          node={nodeOrSpecies(conformerNode)!}
          onClose={() => setConformerNode(null)}
          onStarted={(where) => {
            localJobs.refresh()
            const label = nodeOrSpecies(conformerNode)?.label ?? 'the node'
            setNotice(
              where === 'local'
                ? `CREST conformer search of “${label}” started on this computer; Local jobs shows how it goes and opens the ensemble when it is done.`
                : `CREST conformer search of “${label}” written as a cloud job; Cloud jobs shows where it stands and opens the ensemble when it is done.`,
            )
          }}
          onSettings={() => {
            setConformerNode(null)
            setSettingsSection('local')
            setShowSettings(true)
          }}
        />
      )}
      {showBases && (
        <BasisSetsDialog
          onClose={() => setShowBases(false)}
          onSelectNode={(id) => {
            setView('canvas')
            selectNode(id, true)
          }}
        />
      )}
      {showSettings && settings && (
        <SettingsDialog
          settings={settings}
          investigation={investigation ?? null}
          onSettings={setSettings}
          onError={setError}
          onThermoSaved={(s) => {
            setSettings(s)
            if (s.thermo_scope === 'investigation') reload()
          }}
          onClose={() => setShowSettings(false)}
          section={settingsSection}
        />
      )}
      {sharing && (
        <Modal
          title="Share a read-only copy"
          onClose={() => setSharing(null)}
          actions={
            <>
              <button onClick={() => setSharing(null)}>Cancel</button>
              <button className="primary" disabled={sharing === 'saving'} onClick={saveSnapshot}>
                {sharing === 'saving' ? 'Saving…' : 'Save file'}
              </button>
            </>
          }
        >
          <p>
            Saves this investigation as one HTML file that opens in a current browser, offline, with nothing to install.
            Send it to a supervisor or co-author: they can look around but cannot change anything.
          </p>
          <p>
            It holds the canvas, notes, calculations and their results, the 3D structures and the energies at every level.
            Energy profiles and the table show{' '}
            {drawerPaths.length
              ? `the ${drawerPaths.length === 1 ? 'pathway' : `${drawerPaths.length} pathways`} in “Profile and table”.`
              : 'one pathway per branch. To choose others, add them under “Profile and table” first.'}
          </p>
          <p className="muted small">
            Left out: the investigation folder, the output files themselves, and the change history. Notes are included
            as written.
          </p>
          <label className="check">
            <input
              type="checkbox"
              checked={shareOrigins}
              disabled={sharing === 'saving'}
              onChange={(event) => setShareOrigins(event.target.checked)}
            />
            <span>Include where each file came from (device and original path)</span>
          </label>
          {shareError && <p role="alert">{shareError}</p>}
        </Modal>
      )}
      {subDialog?.kind === 'new' && (
        <NewSubDialog
          canvas={canvas}
          ids={subDialog.ids}
          onClose={() => setSubDialog(null)}
          onDone={(sub) => {
            setSubDialog(null)
            setMulti([])
            choose({ kind: 'sub', id: sub.id })
            reload()
          }}
        />
      )}
      {subDialog?.kind === 'move' && (
        <MoveToDialog
          canvas={canvas}
          ids={subDialog.ids}
          onClose={() => setSubDialog(null)}
          onDone={() => {
            setSubDialog(null)
            setMulti([])
            reload()
          }}
        />
      )}
      {boxEnd && (
        <BoxEndDialog
          canvas={canvas}
          {...boxEnd}
          onClose={() => setBoxEnd(null)}
          onDone={() => {
            setBoxEnd(null)
            reload()
          }}
        />
      )}
      {importRequest && investigation && (
        <ImportDialog
          key={`${importRequest.targetId}-${importRequest.files.length}-${importRequest.files[0]?.name ?? ''}-${importRequest.ensemble?.method ?? ''}-${importRequest.remote?.path ?? ''}-${importRequest.inspection?.id ?? ''}-${importRequest.pathEdge ?? ''}`}
          file={importRequest.files[0] ?? null}
          remote={importRequest.remote ?? null}
          inspection={importRequest.inspection ?? null}
          pathEdge={importRequest.pathEdge ?? null}
          ensemble={importRequest.ensemble ?? null}
          canvasId={openCanvas}
          target={[...canvas.nodes, ...canvas.species].find((n) => n.id === importRequest.targetId) ?? null}
          nodes={[...canvas.nodes, ...canvas.species]}
          asSpecies={importRequest.species ?? false}
          linked={investigation.linked}
          energyUnit={displayUnit(settings).unit}
          energyFactor={displayUnit(settings).factor}
          queued={Math.max(0, importRequest.files.length - 1)}
          position={importRequest.position}
          onClose={nextImport}
          onImported={(imported, message) => {
            setNotice(message)
            choose(imported)
            // A node the backend placed (no drop point) is brought into view.
            const placed = !importRequest.position && !importRequest.targetId && !importRequest.pathEdge
            // An existing node chosen in the preview may be inside a group: the group's card is shown.
            const card = canvas.nodes.find((n) => n.id === imported.id)?.group_id ?? imported.id
            if (imported.kind === 'group' || placed) focusOn(card)
            setView('canvas')
            reload()
            nextImport()
          }}
          onImportFolder={
            importRequest.targetId ||
            importRequest.species ||
            importRequest.files.length > 0 ||
            importRequest.remote ||
            importRequest.inspection
              ? undefined
              : (folder) => {
                  setImportRequest(null)
                  setBatchFolder(folder)
                }
          }
          onInspect={(paths) => {
            setImportRequest(null)
            inspect(paths.map((path) => ({ path })))
          }}
          onScanEditor={(paths) => {
            setImportRequest(null)
            openScanEditor(paths.map((path) => ({ path })))
          }}
        />
      )}
      {remoteFiles && investigation && (
        <RemoteFilesDialog
          server={remoteFiles}
          onClose={() => setRemoteFiles(null)}
          onImport={({ server, paths, batch }) => {
            setRemoteFiles(null)
            if (batch) setRemoteBatch({ server, paths })
            else setImportRequest({ targetId: null, files: [], position: null, remote: { server, path: paths[0] } })
          }}
          onInspect={(targets) => {
            setRemoteFiles(null)
            inspect(targets)
          }}
          onScanEditor={(targets) => {
            setRemoteFiles(null)
            openScanEditor(targets)
          }}
        />
      )}
      {ircNode && investigation && canvas.nodes.some((n) => n.id === ircNode) && (
        <IrcWindow
          key={ircNode}
          node={canvas.nodes.find((n) => n.id === ircNode)!}
          nodes={[...canvas.nodes, ...canvas.species]}
          settings={settings}
          linked={investigation.linked}
          onClose={() => setIrcNode(null)}
          onChanged={(message) => {
            setNotice(message)
            reload()
          }}
          onShowNode={(id) => {
            setIrcNode(null)
            selectNode(id, true)
          }}
          servers={remote?.servers.filter((s) => s.connected) ?? []}
        />
      )}
      {editingNode && investigation && [...canvas.nodes, ...canvas.species].some((n) => n.id === editingNode) && (
        <StructureEditor
          key={editingNode}
          node={[...canvas.nodes, ...canvas.species].find((n) => n.id === editingNode)!}
          nodes={[...canvas.nodes, ...canvas.species]}
          onClose={() => setEditingNode(null)}
          onSaved={(saved, derived) => {
            const original = [...canvas.nodes, ...canvas.species].find((n) => n.id === editingNode)
            setEditingNode(null)
            changed(
              saved,
              derived ? `Saved as a new node derived from “${nodeName(original)}”.` : 'Structure saved.',
            )
          }}
        />
      )}
      {scanEditing && (
        <ScanEditor
          key={scanEditing.id}
          targets={scanEditing.targets}
          settings={settings}
          edges={
            investigation
              ? canvas.transitions.map((t) => ({ id: t.id, name: `${endLabel(canvas, t.source_id)} → ${endLabel(canvas, t.target_id)}` }))
              : null
          }
          servers={remote?.servers.filter((s) => s.connected) ?? []}
          hidden={Boolean(importRequest)}
          onImport={(file, edge) => setImportRequest({ targetId: null, files: [file], position: null, pathEdge: edge })}
          onClose={() => setScanEditing(null)}
        />
      )}
      {inspecting && (
        <InspectWindow
          key={inspecting.id}
          targets={inspecting.targets}
          settings={settings}
          canImport={Boolean(investigation)}
          onClose={() => setInspecting(null)}
          onScanEditor={(target) => {
            setInspecting(null)
            openScanEditor([target])
          }}
          onImport={(found) => {
            setInspecting(null)
            setImportRequest({
              targetId: null,
              files: [],
              position: null,
              inspection: { id: found.id, name: found.name },
            })
          }}
        />
      )}
      {(batchFolder || remoteBatch) && investigation && (
        <BatchImportDialog
          folder={batchFolder ?? ''}
          remote={remoteBatch}
          nodes={[...canvas.nodes, ...canvas.species]}
          linked={investigation.linked}
          canvasId={openCanvas}
          onClose={() => {
            setBatchFolder(null)
            setRemoteBatch(null)
          }}
          onImported={(result, message) => {
            setBatchFolder(null)
            setRemoteBatch(null)
            setNotice(message)
            const first = result.files.find((f) => f.how === 'new' || f.how === 'derived' || f.how === 'group')
            if (first?.group_id) choose({ kind: 'group', id: first.group_id })
            else if (first?.node_id) choose({ kind: 'node', id: first.node_id })
            if (first) focusOn((first.group_id ?? first.node_id)!)
            setView('canvas')
            reload()
          }}
        />
      )}
      {/* D323: last, so it is over any other window */}
      {claudeRequests.length > 0 && (
        <ClaudeRequestDialog key={claudeRequests[0].id} request={claudeRequests[0]} onError={setError} />
      )}
    </StericColourSetting>
  )

  const toggleNode = (id: string) =>
    setMulti((current) => {
      const base = current.length
        ? current
        : selection?.kind === 'node' || selection?.kind === 'group' || selection?.kind === 'sub'
          ? [selection.id]
          : []
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id]
    })

  // D226: what Claude asks this page to do, with the code its own buttons and menus use. The
  // answer goes back to Claude; a refusal says why in words it can act on.
  usePageCommands(pageCommands, async (action, params, commandId): Promise<PageResult> => {
    const named = (id: string) =>
      canvas.nodes.find((n) => n.id === id)?.label ??
      canvas.groups.find((g) => g.id === id)?.label ??
      subs.find((b) => b.id === id)?.label ??
      ''
    // The canvas is not drawn in History and Analyses: go there, and let it measure its cards.
    const toCanvas = async () => {
      if (view === 'canvas') return
      setView('canvas')
      await new Promise((resolve) => setTimeout(resolve, 500))
    }
    if (action === 'tidy') {
      await toCanvas()
      return askCanvas(`tidy-all:${String(params.mode ?? 'columns')}`)
    }
    if (action === 'canvas_image') {
      await toCanvas()
      const { name, url } = (await askCanvas(`image:${String(params.what)}:${String(params.format)}`)) as {
        name: string
        url: string
      }
      return api.savePageFile(commandId, name, await (await fetch(url)).blob())
    }
    if (action === 'profile_image') {
      const profile = params.profile_id as string | undefined
      if (profile !== undefined && !(await api.energyProfiles()).some((p) => p.id === profile))
        throw new Error('No saved energy profile has this id')
      await toCanvas()
      if (profile !== undefined && profile !== drawerView?.profile_id) {
        // D190: the drawer starts anew on that profile; the figure waits for its numbers.
        setDrawerView((current) => ({ tab: current?.tab ?? 'profile', profile_id: profile }))
        setDrawerKey((k) => k + 1)
      }
      const figure = await new Promise<{ name: string; blob: Blob } | { error: string }>((resolve) => {
        figureAsked.current?.({ error: 'Another figure was asked for' })
        figureAsked.current = resolve
        ask('drawer', `figure:${String(params.format)}`)
      })
      if ('error' in figure) throw new Error(figure.error)
      return api.savePageFile(commandId, figure.name, figure.blob)
    }
    if (action === 'undo_tidy') {
      if (!tidyUndo)
        throw new Error('There is no Tidy to undo: a card was moved since, another canvas is open, or none was done')
      await undoTidy()
      return { undone: true }
    }
    if (action === 'groups') {
      const open = params.open === true
      const ids = (params.ids as string[] | undefined) ?? []
      const unknown = ids.filter((id) => !canvas.groups.some((g) => g.id === id) && !subs.some((b) => b.id === id))
      if (unknown.length) throw new Error(`No group or sub-investigation has the id ${unknown.join(', ')}`)
      if (!ids.length) {
        setGroupsOpen(open)
        return { [open ? 'expanded' : 'collapsed']: shownGroups.map((g) => g.label || 'Group') }
      }
      setExpanded((current) => {
        const next = new Set(current)
        for (const id of ids) {
          if (open) next.add(id)
          else next.delete(id)
        }
        return next
      })
      return { [open ? 'expanded' : 'collapsed']: ids.map(named) }
    }
    if (action === 'show') {
      const id = params.id as string | null | undefined
      await toCanvas()
      if (!id) {
        ask('canvas', 'fit-all')
        return { shown: 'the whole canvas' }
      }
      if (canvas.nodes.some((n) => n.id === id) || canvas.species.some((n) => n.id === id)) {
        selectNode(id, true)
        return { shown: named(id) || canvas.species.find((n) => n.id === id)?.label || 'node', kind: 'node' }
      }
      const group = canvas.groups.some((g) => g.id === id)
      if (group || subs.some((b) => b.id === id)) {
        choose({ kind: group ? 'group' : 'sub', id })
        reveal(id)
        focusOn(id)
        return { shown: named(id), kind: group ? 'group' : 'sub-investigation' }
      }
      if (canvas.transitions.some((t) => t.id === id)) {
        choose({ kind: 'edge', id })
        const on = transitionCanvas(canvas, id)
        if (!visibleCanvases(subs, openCanvas, expanded).has(on)) setCanvasId(on)
        return { shown: 'edge', kind: 'edge' }
      }
      const branch = canvas.branches.find((b) => b.id === id)
      if (branch) {
        choose({ kind: 'branch', id })
        return { shown: branch.name, kind: 'branch' }
      }
      throw new Error('No node, group, sub-investigation, edge or branch has this id')
    }
    if (action === 'canvas') {
      const id = (params.sub_id as string | null | undefined) ?? null
      if (id !== null && !subs.some((b) => b.id === id)) throw new Error('No sub-investigation has this id')
      setView('canvas')
      choose(null)
      setCanvasId(id)
      return { canvas: id === null ? 'the main canvas' : named(id) || 'Sub-investigation' }
    }
    if (action === 'view') {
      const set: PageResult = {}
      const level =
        params.level === undefined ? levelOption : (energyOptions?.levels.find((l) => l.key === params.level) ?? null)
      if (params.level !== undefined && !level) {
        const known = (energyOptions?.levels ?? []).map((l) => l.key).join(', ')
        throw new Error(`No level has this key. The levels with energies: ${known || 'none yet'}`)
      }
      const type = params.energy_type as EnergyType | undefined
      if (type !== undefined && !level?.types.includes(type))
        throw new Error(`This level has no ${type}. It has: ${level?.types.join(', ') || 'no energies'}`)
      const reference = params.reference_id as string | undefined
      if (reference !== undefined && !canvas.nodes.some((n) => n.id === reference) && !canvas.groups.some((g) => g.id === reference))
        throw new Error('No node or group has the id given as the reference')
      const profile = params.profile_id as string | undefined
      if (profile !== undefined && !(await api.energyProfiles()).some((p) => p.id === profile))
        throw new Error('No saved energy profile has this id')
      if (params.mode !== undefined) {
        chooseMode(params.mode as ViewMode)
        set.mode = params.mode
      }
      if (params.level !== undefined && level) {
        setEnergyLevel(level.key)
        set.level = level.key
      }
      if (type !== undefined) {
        setEnergyType(type)
        set.energy_type = type
      }
      if (reference !== undefined) {
        setReferenceId(reference)
        set.reference = named(reference)
      }
      if (params.edge_energies !== undefined) {
        setEdgeEnergies(params.edge_energies === true)
        set.edge_energies = params.edge_energies === true
      }
      const tab = params.drawer_tab as 'profile' | 'table' | undefined
      if (profile !== undefined || tab !== undefined) {
        // D190: the drawer starts anew on that profile or tab, open below the canvas.
        setDrawerView((current) => ({
          tab: tab ?? current?.tab ?? 'profile',
          profile_id: profile ?? current?.profile_id ?? null,
        }))
        setDrawerKey((k) => k + 1)
        if (tab !== undefined) set.drawer_tab = tab
        if (profile !== undefined) set.profile_id = profile
      }
      if (params.drawer !== undefined || profile !== undefined || tab !== undefined) {
        const open = params.drawer !== false
        setDrawerOpen(open)
        if (open) setView('canvas')
        set.drawer = open
      }
      return { set }
    }
    throw new Error(`This version of the page cannot do '${action}'`)
  })

  // The canvas is memoised: what it is handed keeps its identity, so a render of the app for
  // something else (a notice, the inspector's splitter dragged) does not draw every card and
  // arrow again. Each calls the latest handler, with this render's records.
  const canvasHandlers = {
    select: useStable((next: Selection) => {
      setNotice(null)
      choose(next)
    }),
    openRecord: useStable(openRecord),
    toggleNode: useStable(toggleNode),
    connect: useStable((source: string, target: string, sides: TransitionSides) =>
      // D193: an arrow to a closed box ends at a node inside it, picked in a dialog.
      subs.some((b) => b.id === source || b.id === target)
        ? setBoxEnd({ source, target, sides })
        : api.createTransition(source, target, sides).then(reload, (err: unknown) => setError(errorText(err))),
    ),
    moveEnds: useStable((ids: string[], sides: TransitionSides) =>
      Promise.all(ids.map((id) => api.updateTransition(id, sides))).then(reload, (err: unknown) =>
        setError(errorText(err)),
      ),
    ),
    addNode: useStable(addNode),
    importFiles: useCallback(() => setImportRequest({ targetId: null, files: [], position: null }), []),
    dropFiles: useCallback(
      (files: File[], targetId: string | null, position: { x: number; y: number }) =>
        setImportRequest({ targetId, files, position }),
      [],
    ),
    dragged: useStable(dragged),
    tidy: useStable(tidy),
    error: useStable(canvasError),
    image: useStable(canvasImage),
    figure: useStable((figure: { name: string; blob: Blob } | { error: string }) => {
      figureAsked.current?.(figure)
      figureAsked.current = null
    }),
    undoTidy: useStable(undoTidy),
    setGroupsOpen: useStable(setGroupsOpen),
  }

  if (investigation === undefined) return <p className="loading">Connecting to backend…</p>

  if (investigation === null) {
    return (
      <StartPage
        settings={settings}
        error={error}
        onNew={() => setPicker('create')}
        onBuild={() => {
          buildAfterCreate.current = true
          setPicker('create')
        }}
        onOpen={() => setPicker('open')}
        onClone={() => setCloning('address')}
        onScanEditor={() => openScanEditor([])}
        onOpenFolder={openFolder}
        onForget={(folder) => api.forgetRecent(folder).then(setSettings, (err: unknown) => setError(errorText(err)))}
        playgrounds={playgroundRows}
        onNewPlayground={(folder, name) => setPlaygroundFor({ folder, name })}
        onDiscardPlayground={setDiscarding}
        onMergePlayground={(folder) => startMerge(folder)}
        onDetachPlayground={setDetaching}
        notices={<LaunchNotices />}
      >
        {dialogs}
        {playgroundFor && (
          <NewPlaygroundDialog
            original={playgroundFor.name}
            folder={playgroundFor.folder}
            taken={(playgroundRows[playgroundFor.folder] ?? []).map((row) => row.name)}
            onCancel={() => setPlaygroundFor(null)}
            onMake={(name) => makePlayground(playgroundFor.folder, name)}
          />
        )}
        {discarding && (
          <DiscardPlaygroundDialog
            folder={discarding}
            onCancel={() => setDiscarding(null)}
            onDiscarded={() => discarded(false)}
          />
        )}
        {detachDialog}
      </StartPage>
    )
  }

  const selectedNode =
    selection?.kind === 'node'
      ? (canvas.nodes.find((n) => n.id === selection.id) ?? canvas.species.find((n) => n.id === selection.id))
      : undefined
  const selectedGroup = selection?.kind === 'group' ? canvas.groups.find((g) => g.id === selection.id) : undefined
  const selectedEdge = selection?.kind === 'edge' ? canvas.transitions.find((t) => t.id === selection.id) : undefined
  const selectedBranch = selection?.kind === 'branch' ? canvas.branches.find((b) => b.id === selection.id) : undefined
  const selectedSub = selection?.kind === 'sub' ? subs.find((b) => b.id === selection.id) : undefined
  const selectGroup = (id: string) => {
    choose({ kind: 'group', id })
    reveal(id)
    focusOn(id)
  }
  const selectSub = (id: string) => {
    choose({ kind: 'sub', id })
    reveal(id)
    focusOn(id)
  }
  const selectBranch = (id: string) => choose({ kind: 'branch', id })
  const selectEdge = (id: string) => {
    choose({ kind: 'edge', id })
    // D193: the canvas that draws it with both ends.
    const on = transitionCanvas(canvas, id)
    if (canvas.transitions.some((t) => t.id === id) && !visibleCanvases(subs, openCanvas, expanded).has(on)) setCanvasId(on)
  }
  const cleared = () => {
    choose(null)
    reload()
  }

  // D83: one outcome per selected TS or group, named after it; the user renames them later.
  const newSelectivity = (nodes: Node[], groups: Group[]) => {
    const used = new Set<string>()
    const outcomes = [...groups, ...nodes].map((item) => {
      const base = ('kind' in item ? nodeName(item) : item.label || 'Group').trim()
      let name = base
      for (let n = 2; used.has(name); n++) name = `${base} (${n})`
      used.add(name)
      return { name, members: [item.id], experimental: null }
    })
    api
      .selectivities()
      .then((existing) => {
        const taken = new Set(existing.map((s) => s.name))
        let n = existing.length + 1
        while (taken.has(`Selectivity ${n}`)) n++
        return api.createSelectivity({
          name: `Selectivity ${n}`,
          level: levelKey,
          // D103: balanced from the energy view's reference, as the node cards are
          reference_id: referenceId,
          outcomes,
        })
      })
      .then(
        (created) => {
          setOpenAnalysis(created.id)
          setView('analyses')
          reload()
        },
        (err: unknown) => setError(errorText(err)),
      )
  }

  // D171: a conformer equilibrium of the selected conformers, TSs and groups.
  const newEquilibrium = (nodes: Node[], groups: Group[]) => {
    const members = [...groups.map((g) => g.id), ...nodes.map((n) => n.id)].map((id) => ({ id, count: 1 }))
    api
      .equilibria()
      .then((existing) => {
        const taken = new Set(existing.map((e) => e.name))
        let n = existing.length + 1
        while (taken.has(`Conformer equilibrium ${n}`)) n++
        return api.createEquilibrium({ name: `Conformer equilibrium ${n}`, level: levelKey, members })
      })
      .then(
        (created) => {
          setOpenAnalysis(created.id)
          setView('analyses')
          reload()
        },
        (err: unknown) => setError(errorText(err)),
      )
  }

  // D86: a turnover of a closed pathway from the drawer, named after the pathway.
  const newTurnover = (path: string[], name: string) => {
    api
      .turnovers()
      .then((existing) => {
        const taken = new Set(existing.map((t) => t.name))
        let unique = name
        for (let n = 2; taken.has(unique); n++) unique = `${name} (${n})`
        return api.createTurnover({ name: unique, path, level: levelKey })
      })
      .then(
        (created) => {
          setOpenAnalysis(created.id)
          setView('analyses')
          reload()
        },
        (err: unknown) => setError(errorText(err)),
      )
  }

  const syncItems: MenuItem[] = investigation.playground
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
  // D180: the investigation menu's commands; the palette offers them too (D184).
  const investigationItems: MenuItem[] = [
    { label: 'New investigation…', icon: 'plus', onSelect: () => setPicker('create') },
    { label: 'Open investigation…', icon: 'folder', onSelect: () => setPicker('open') },
    { label: 'Close investigation', icon: 'x', onSelect: close },
    // D235: a playground stays on this computer, so it has no Sync (Q71)
    ...syncItems,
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

  // D184: the right-click menus and the palette. Every entry runs what a panel, the outline or a
  // bar already does: directly when App holds it, else asked of the panel (`ask`), which runs its
  // own code with its own checks and dialogs.
  const nodeOrSpeciesName = (n: Node) => n.label || (n.kind === 'species' ? 'Untitled species' : 'Untitled node')
  const startPathway = () => {
    setView('canvas')
    setDrawerOpen(true)
    ask('drawer', 'start')
  }
  /** D314 (d): the drawer adds `id` to the pathway (by its place in the profile) as it has it now. */
  const placeOnProfile = (profile: string, side: 'after' | 'before', at: number, id: string) => {
    setView('canvas')
    setDrawerOpen(true)
    ask('drawer', `place:${side}:${at}:${id}:${profile}`)
  }
  /** D314 (d): "Add to energy profile ▸": where `id` fits on each pathway of the profile open in
   * the drawer, and starting a new pathway with it. */
  const addToProfile = (id: string, separated: boolean): MenuItem => {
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
            onSelect: () => entry.side && found?.profile && placeOnProfile(found.profile, entry.side, entry.at, id),
          }),
        ),
        { label: 'Start a new pathway here', separated: !!found?.entries.length, onSelect: startPathway },
      ],
    }
  }
  const importOnto = (id: string) => setImportRequest({ targetId: id, files: [], position: null })
  // As the coordinates' Copy does (FR-3D-06).
  const copyXyz = (node: Node) => {
    if (!node.xyz) return
    navigator.clipboard.writeText(node.xyz).then(
      () => setNotice(`Copied the xyz of “${nodeOrSpeciesName(node)}” to the clipboard.`),
      () => setError('The browser did not allow copying; use Copy under Coordinates in the node’s panel.'),
    )
  }
  const statusItems = (current: Status, set: (status: Status) => Promise<unknown>): MenuItem => ({
    label: 'Status',
    icon: 'clock',
    aside: STATUS_LABEL[current],
    onSelect: () => undefined,
    items: STATUSES.map((s) => ({
      label: s.label,
      checked: s.value === current,
      onSelect: () => void set(s.value).then(reload, (err: unknown) => setError(errorText(err))),
    })),
  })
  const goTo = (id: string) =>
    canvas.groups.some((g) => g.id === id)
      ? selectGroup(id)
      : subs.some((b) => b.id === id)
        ? selectSub(id)
        : selectNode(id, true)
  // D193: "Move to…" and "Move into new sub-investigation…", for a record or the selection.
  const moveItems = (ids: string[]): MenuItem[] => [
    { label: 'Move to…', icon: 'layers', separated: true, onSelect: () => setSubDialog({ kind: 'move', ids }) },
    {
      label: 'Move into new sub-investigation…',
      icon: 'layers',
      onSelect: () => setSubDialog({ kind: 'new', ids }),
    },
  ]

  const nodeItems = (node: Node): MenuItem[] => {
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
      !species && addToProfile(node.id, true),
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
      { ...statusItems(node.status, (status) => api.updateNode(node.id, { status })), separated: species },
      !species && { label: 'Add pinned note', icon: 'note', onSelect: () => setNoteEditing({ nodeId: node.id }) },
      ...(species ? [] : moveItems([node.id])),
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

  const groupItems = (group: Group): MenuItem[] => {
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
      addToProfile(group.id, false),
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
      ...moveItems([group.id]),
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

  const subItems = (sub: SubInvestigation): MenuItem[] => [
    { label: 'Open', icon: 'enter', onSelect: () => setCanvasId(sub.id) },
    {
      label: expanded.has(sub.id) ? 'Collapse' : 'Expand here',
      icon: 'layers',
      onSelect: () => toggleGroup(sub.id),
    },
    ...moveItems([sub.id]),
    {
      label: 'Remove sub-investigation…',
      icon: 'trash',
      shortcut: 'Del',
      danger: true,
      separated: true,
      onSelect: () => ask(sub.id, 'remove'),
    },
  ]

  const edgeItems = (edge: Transition): MenuItem[] => [
    { label: `Go to start: ${endLabel(canvas, edge.source_id)}`, icon: 'arrowright', onSelect: () => goTo(edge.source_id) },
    { label: `Go to end: ${endLabel(canvas, edge.target_id)}`, icon: 'arrowright', onSelect: () => goTo(edge.target_id) },
    { ...statusItems(edge.status, (status) => api.updateTransition(edge.id, { status })), separated: true },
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
  const tidyItems = (what: 'tidy' | 'tidy-all'): MenuItem[] =>
    TIDY_MODES.map(({ mode: layout, label, title }) => ({ label, title, onSelect: () => ask('canvas', `${what}:${layout}`) }))
  const selectionItems = (): MenuItem[] => [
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
    ...moveItems(multi),
    { label: 'Fit to selection', icon: 'fit', shortcut: 'F', separated: true, onSelect: () => ask('canvas', 'fit') },
    { label: 'Tidy selection', icon: 'tidy', onSelect: () => ask('canvas', 'tidy'), items: tidyItems('tidy') },
    ...(tidyUndo ? [{ label: 'Undo tidy', icon: 'undo', onSelect: undoTidy } satisfies MenuItem] : []),
  ]

  const paneItems = (at: { x: number; y: number }): MenuItem[] => [
    { label: 'Add node here', icon: 'plus', onSelect: () => addNode(at) },
    {
      label: 'Import file here…',
      icon: 'upload',
      onSelect: () => setImportRequest({ targetId: null, files: [], position: at }),
    },
    { label: 'Fit view', icon: 'fit', shortcut: 'F', separated: true, onSelect: () => ask('canvas', 'fit-all') },
    { label: 'Tidy canvas', icon: 'tidy', onSelect: () => ask('canvas', 'tidy-all'), items: tidyItems('tidy-all') },
    ...(tidyUndo ? [{ label: 'Undo tidy', icon: 'undo', onSelect: undoTidy } satisfies MenuItem] : []),
    { label: 'Search and commands…', icon: 'search', shortcut: PALETTE_KEY, onSelect: () => setPalette(true) },
    { label: 'Keyboard shortcuts', icon: 'keyboard', shortcut: '?', onSelect: () => setShortcuts(true) },
  ]

  const stepName = (id: string | null) => {
    const step = id ? canvas.steps.find((s) => s.id === id) : undefined
    return step ? step.name || 'Unnamed step' : null
  }
  const branchName = (id: string | null) => {
    const branch = id ? canvas.branches.find((b) => b.id === id) : undefined
    return branch ? branch.name || 'Unnamed branch' : null
  }

  /** The open menu's heading and entries; none when its record is gone. */
  const menuContent = (): { label: string; heading: MenuHeading; items: MenuItem[] } | null => {
    if (!menu) return null
    const { target } = menu
    if (target.kind === 'node') {
      const node = canvas.nodes.find((n) => n.id === target.id)
      if (!node) return null
      const detail = [node.role === 'transition_state' ? 'TS' : null, stepName(node.step_id)].filter(Boolean).join(' · ')
      return {
        label: 'Node actions',
        heading: { title: nodeOrSpeciesName(node), detail: detail || undefined },
        items: nodeItems(node),
      }
    }
    if (target.kind === 'group') {
      const group = canvas.groups.find((g) => g.id === target.id)
      if (!group) return null
      const count = group.member_ids.length
      return {
        label: 'Group actions',
        heading: { title: group.label || 'Group', detail: `group · ${count} member${count === 1 ? '' : 's'}` },
        items: groupItems(group),
      }
    }
    if (target.kind === 'sub') {
      const sub = subs.find((b) => b.id === target.id)
      if (!sub) return null
      return {
        label: 'Sub-investigation actions',
        heading: { title: subName(sub), detail: 'sub-investigation' },
        items: subItems(sub),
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
        items: edgeItems(edge),
      }
    }
    if (target.kind === 'selection') {
      if (multiNodes.length + multiGroups.length + multiSubs.length < 2) return null
      const parts = [
        multiNodes.length && `${multiNodes.length} node${multiNodes.length === 1 ? '' : 's'}`,
        multiGroups.length && `${multiGroups.length} group${multiGroups.length === 1 ? '' : 's'}`,
        multiSubs.length && `${multiSubs.length} sub-investigation${multiSubs.length === 1 ? '' : 's'}`,
      ].filter(Boolean)
      return { label: 'Selection actions', heading: { title: `${parts.join(' and ')} selected` }, items: selectionItems() }
    }
    if (target.kind === 'pane')
      return { label: 'Canvas actions', heading: { title: 'Canvas' }, items: paneItems(target.at) }
    return null
  }

  /** D184: the palette's entries: the selection's commands first, then the app's; the nodes,
   * branches and steps. A command's submenu is one entry per choice. */
  const paletteEntries = (): PaletteEntry[] => {
    const entries: PaletteEntry[] = []
    const command = (id: string, label: string, icon: IconName, run: () => void, extra: Partial<PaletteEntry> = {}) =>
      entries.push({ id: `command:${id}`, group: 'Commands', label, icon, run, ...extra })
    const fromMenu = (prefix: string, items: MenuItem[]) => {
      for (const item of items) {
        if (item.disabled) continue
        if (item.items) {
          for (const choice of item.items)
            if (!choice.disabled && !choice.checked)
              command(
                `${prefix}:${item.label}:${choice.label}`,
                `${prefix}: ${item.label}: ${choice.label}`,
                item.icon ?? 'more',
                choice.onSelect,
              )
        } else {
          command(`${prefix}:${item.label}`, `${prefix}: ${item.label}`, item.icon ?? 'more', item.onSelect, {
            shortcut: item.shortcut,
          })
        }
      }
    }
    if (multiNodes.length + multiGroups.length + multiSubs.length >= 2) fromMenu('Selection', selectionItems())
    else if (selectedNode) fromMenu(nodeOrSpeciesName(selectedNode), nodeItems(selectedNode))
    else if (selectedGroup) fromMenu(selectedGroup.label || 'Group', groupItems(selectedGroup))
    else if (selectedSub) fromMenu(subName(selectedSub), subItems(selectedSub))
    else if (selectedEdge)
      fromMenu(
        `${endLabel(canvas, selectedEdge.source_id)} → ${endLabel(canvas, selectedEdge.target_id)}`,
        edgeItems(selectedEdge),
      )

    const onCanvas = (run: () => void) => () => {
      setView('canvas')
      run()
    }
    command('add-node', 'Add node', 'plus', onCanvas(() => addNode()))
    const importFiles = () => setImportRequest({ targetId: null, files: [], position: null })
    command('import', 'Import output files…', 'upload', importFiles, { keywords: 'Gaussian ORCA xTB CREST' })
    command('add-species', 'Add free species', 'plus', addSpecies)
    command('import-species', 'Import free species…', 'upload', () =>
      setImportRequest({ targetId: null, files: [], position: null, species: true }),
    )
    command('view-canvas', 'Go to Canvas', 'hexagon', () => setView('canvas'))
    command('view-history', 'Go to History', 'clock', () => setView('history'))
    command('view-analyses', 'Go to Analyses', 'chart', () => setView('analyses'))
    const analysis = (action: string) => () => {
      setOpenAnalysis(null)
      setView('analyses')
      ask('analyses', action)
    }
    command('new-selectivity', 'New selectivity', 'chart', analysis('new-selectivity'), {
      keywords: 'compare TSs ΔΔG‡ ratio ee de',
    })
    command('new-turnover', 'New turnover', 'chart', analysis('new-turnover'), { keywords: 'TOF energetic span cycle' })
    command('new-equilibrium', 'New conformer equilibrium', 'chart', analysis('new-equilibrium'), {
      keywords: 'populations Boltzmann',
    })
    const modes: [ViewMode, string, string][] = [
      ['compact', 'Compact', 'C'],
      ['energy', 'Energy', 'E'],
      ['structure', 'Structure', 'S'],
    ]
    for (const [value, label, key] of modes)
      if (mode !== value)
        command(`mode-${value}`, `Node view: ${label}`, 'cube', onCanvas(() => chooseMode(value)), { shortcut: key })
    command('fit', 'Fit view', 'fit', onCanvas(() => ask('canvas', 'fit')), { shortcut: 'F', keywords: 'zoom' })
    for (const { mode: layout, label } of TIDY_MODES)
      command(`tidy-${layout}`, `Tidy canvas: ${label}`, 'tidy', onCanvas(() => ask('canvas', `tidy-all:${layout}`)), {
        keywords: 'layout arrange overlap columns springs force cycle',
      })
    if (tidyUndo) command('undo-tidy', 'Undo tidy', 'undo', onCanvas(undoTidy), { keywords: 'layout positions' })
    for (const item of groupsItems)
      if (!item.disabled)
        command(item.label.toLowerCase().replaceAll(' ', '-'), item.label, 'group', onCanvas(item.onSelect), {
          keywords: 'open close fold unfold members',
        })
    const drawer = drawerOpen ? 'Hide profile and table' : 'Show profile and table'
    command('drawer', drawer, 'bottompanel', onCanvas(() => setDrawerOpen(!drawerOpen)), {
      shortcut: 'P',
      keywords: 'energy profile drawer pathway',
    })
    // D330: what the Export menus of the drawer and the canvas offer.
    if (levelKey && drawerPaths.length)
      for (const [format, label] of [
        ['csv', 'Export energy table as CSV'],
        ['png', 'Export profile as PNG'],
        ['svg', 'Export profile as SVG'],
      ] as const)
        command(
          `export-${format}`,
          label,
          'download',
          onCanvas(() => {
            setDrawerOpen(true)
            ask('drawer', `export:${format}`)
          }),
          { keywords: 'download figure image' },
        )
    if (view === 'canvas' && canvas.nodes.length)
      for (const [part, partName] of [
        ['full', 'whole canvas'],
        ['viewport', 'visible area'],
      ])
        for (const format of ['png', 'svg'])
          command(
            `image-${part}-${format}`,
            `Export canvas image: ${partName} as ${format.toUpperCase()}`,
            'download',
            () => ask('canvas', `export:${part}:${format}`),
            { keywords: 'download figure picture' },
          )
    command('edge-energies', edgeEnergies ? 'Hide energies on arrows' : 'Show energies on arrows', 'chart', () =>
      setEdgeEnergies(!edgeEnergies),
    )
    for (const level of energyOptions?.levels ?? [])
      if (level.key !== levelKey)
        command(`level-${level.key}`, `Energies: ${level.label}`, 'flask', () => setEnergyLevel(level.key), {
          keywords: 'level of theory',
        })
    for (const type of levelOption?.types ?? []) {
      if (type === shownType) continue
      const name = energyTypeName(
        type,
        energyOptions?.temperature,
        energyOptions?.cutoff,
        energyOptions?.standard_state,
        levelOption?.job_temperatures,
      )
      command(`type-${type}`, `Energy type: ${name}`, 'flask', () => setEnergyType(type))
    }
    if (levelOption?.bsse)
      command('bsse', withBsse ? 'Energies without BSSE' : 'Energies with BSSE', 'flask', () => setWithBsse(!withBsse))
    if (hiddenCount(filters)) command('filters-all', 'Filters: show all', 'filter', () => setFilters(NO_FILTERS))
    if (openProposals(canvas) || filters.review)
      command('filter-review', filters.review ? 'Filter: show all edges, not only those to review' : 'Filter: only edges to review', 'filter', () =>
        setFilters({ ...filters, review: !filters.review }),
      )
    const filter = (key: 'branches' | 'statuses' | 'steps', value: string, label: string) => {
      const off = filters[key].includes(value)
      command(`filter-${key}-${value}`, `Filter: ${off ? 'show' : 'hide'} ${label}`, 'filter', () =>
        setFilters({ ...filters, [key]: off ? filters[key].filter((v) => v !== value) : [...filters[key], value] }),
      )
    }
    for (const b of canvas.branches) filter('branches', b.id, `branch ${b.name || 'Unnamed branch'}`)
    for (const st of STATUSES) filter('statuses', st.value, `${st.label.toLowerCase()} nodes and transitions`)
    for (const st of canvas.steps) filter('steps', st.id, `step ${st.name || 'Unnamed step'}`)
    command('scan-editor', 'Scan editor', 'wave', () => openScanEditor([]))
    // D235 (Q71): cloud jobs need a linked repository, which a playground never has
    if (!investigation.playground) command('cloud-jobs', 'Cloud jobs', 'cloud', () => setShowJobs(true))
    command('local-jobs', 'Local jobs', 'flask', () => setShowLocalJobs(true))
    command('claude', sideTab === 'claude' ? 'Hide the Claude panel' : 'Claude panel', 'spark', () =>
      setSideTab(sideTab === 'claude' ? null : 'claude'),
    )
    if (!investigation.read_only)
      command('build-mechanism', 'Build mechanism from folder…', 'spark', () => setBuilding(true), {
        keywords: 'Claude playground outputs import link',
      })
    if (remote?.enabled)
      command('hpc', hpcLabel(remote.servers), 'terminal', () => {
        const first = remote.servers.find((server) => server.connected)
        setSideTab(first?.id ?? HPC)
      }, { keywords: 'cluster server ssh Saga' })
    for (const item of investigationItems)
      if (!item.disabled)
        command(`investigation:${item.label}`, item.label, item.icon ?? 'more', item.onSelect, { keywords: 'investigation' })
    command('settings', 'Settings', 'sliders', () => openSettings())
    for (const [id, title] of Object.entries(SETTINGS_SECTIONS))
      command(`settings-${id}`, `Settings: ${title}`, 'sliders', () => openSettings(id), {
        keywords: id === 'thermochemistry' ? 'quasi-harmonic G temperature cutoff standard state 1 M' : undefined,
      })
    // D185: the theme, as in Settings, General.
    for (const [theme, label] of [
      ['light', 'Light'],
      ['dark', 'Dark'],
      ['system', 'Follow system'],
    ] as const)
      if (settings && settings.theme !== theme)
        command(
          `theme-${theme}`,
          `Theme: ${label}`,
          'moon',
          () => {
            api.saveSettings({ theme }).then(setSettings, (err: unknown) => setError(errorText(err)))
          },
          { keywords: 'dark mode light mode colours' },
        )
    command('shortcuts', 'Keyboard shortcuts', 'keyboard', () => setShortcuts(true), { shortcut: '?' })

    for (const node of [...canvas.nodes, ...canvas.species]) {
      const energy = node.kind === 'species' ? null : cardEnergy(canvasEnergy, node.id)
      const branch = branchName(node.branch_id)
      const place = node.kind === 'species' ? '' : placeText(canvas, node.id)
      const detail = [
        node.kind === 'species' ? 'free species' : stepName(node.step_id),
        branch && `branch ${branch}`,
        place,
        energy?.value != null && energy.value !== '…' ? `${energy.type} ${minus(energy.value)}` : null,
      ].filter(Boolean)
      entries.push({
        id: `node:${node.id}`,
        group: 'Nodes',
        label: nodeOrSpeciesName(node),
        icon: 'cube',
        ts: node.role === 'transition_state' && node.kind !== 'species',
        detail: detail.join(' · ') || undefined,
        keywords: [
          stepName(node.step_id),
          branch,
          node.role === 'transition_state' ? 'TS transition state' : null,
          node.formula,
          place,
          ...node.tags,
        ]
          .filter(Boolean)
          .join(' '),
        run: () => selectNode(node.id, true),
      })
    }
    // D193: a sub-investigation opens its canvas.
    for (const sub of subs) {
      const place = placeText(canvas, sub.id)
      entries.push({
        id: `sub:${sub.id}`,
        group: 'Sub-investigations',
        label: subName(sub),
        icon: 'layers',
        detail: [contentsText(sub), place].filter(Boolean).join(' · '),
        keywords: `sub-investigation open ${place}`,
        run: () => {
          setView('canvas')
          setCanvasId(sub.id)
          choose(null)
        },
      })
    }
    for (const branch of canvas.branches) {
      const count = canvas.nodes.filter((n) => n.branch_id === branch.id).length
      entries.push({
        id: `branch:${branch.id}`,
        group: 'Branches',
        label: branch.name || 'Unnamed branch',
        icon: 'branch',
        colour: branch.colour,
        detail: `${count} node${count === 1 ? '' : 's'}`,
        run: () => {
          setView('canvas')
          selectBranch(branch.id)
          const first = canvas.nodes.find((n) => n.branch_id === branch.id && !n.on_edge)
          if (first) focusOn(first.group_id ?? first.id)
        },
      })
    }
    canvas.steps.forEach((step, index) => {
      const members = canvas.nodes.filter((n) => n.step_id === step.id && !n.on_edge)
      entries.push({
        id: `step:${step.id}`,
        group: 'Steps',
        label: step.name || 'Unnamed step',
        icon: 'arrowright',
        detail: `step ${index + 1} · ${members.length} node${members.length === 1 ? '' : 's'}`,
        run: () => {
          // The step's nodes selected together, and fitted into view.
          if (members.length === 1) return selectNode(members[0].id, true)
          setView('canvas')
          setSelection(null)
          setMulti(members.map((n) => n.id))
          if (members.length) ask('canvas', `fit:${[...new Set(members.map((n) => n.group_id ?? n.id))].join(',')}`)
        },
      })
    })
    return entries
  }

  const openSettings = (section?: string) => {
    setSettingsSection(section)
    setShowSettings(true)
  }

  /** D184: Ctrl K (⌘ K) anywhere but in a terminal or Ketcher; the single keys only while the
   * canvas has the focus, never while typing, and not under a dialog. */
  const onKey = (event: KeyboardEvent) => {
    const target = event.target instanceof HTMLElement ? event.target : null
    if (isPaletteKey(event)) {
      if (palette) {
        event.preventDefault()
        setPalette(false)
        return
      }
      if (target?.closest('.xterm, .ketcher-drawer') || dialogOpen()) return
      event.preventDefault()
      setMenu(null)
      setPalette(true)
      return
    }
    if (palette || menu || shortcuts || dialogOpen() || view !== 'canvas') return
    if (typingIn(target)) return
    const onCanvasFocus = !target || target === document.body || target.closest('.canvas') !== null
    if (!onCanvasFocus || target?.closest('button, a, [role="menuitem"]')) return
    const node = selectedNode && selectedNode.kind !== 'species' && multi.length < 2 ? selectedNode : null
    const mod = MAC ? event.metaKey : event.ctrlKey
    if (mod && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'c') {
      if (!node?.xyz || window.getSelection()?.toString()) return
      event.preventDefault()
      copyXyz(node)
      return
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return
    const key = event.key
    const run = (action: () => void) => {
      event.preventDefault()
      action()
    }
    if (key === '?') run(() => setShortcuts(true))
    else if (key === ' ' && node?.xyz) run(() => ask(node.id, 'open-3d'))
    else if (key === 'Delete' || key === 'Backspace') {
      if (multi.length >= 2) return
      if (node) run(() => ask(node.id, 'delete'))
      else if (selectedGroup) run(() => ask(selectedGroup.id, 'remove'))
      else if (selectedSub) run(() => ask(selectedSub.id, 'remove'))
      else if (selectedEdge) run(() => ask(selectedEdge.id, 'delete'))
    } else if (key === 'Escape' && openCanvas !== null && !selection && multi.length < 2) {
      // D193: Esc with nothing selected goes up to the canvas the open box is on.
      run(() => setCanvasId(subs.find((b) => b.id === openCanvas)?.parent_id ?? null))
    } else if (key.length === 1) {
      const letter = key.toLowerCase()
      const record = multi.length < 2 ? (node ?? selectedGroup) : undefined
      if (letter === 'r' && record) run(() => setReferenceId(record.id))
      else if (letter === 'i' && node) run(() => importOnto(node.id))
      else if (letter === 'f') run(() => ask('canvas', 'fit'))
      else if (letter === 'c') run(() => chooseMode('compact'))
      else if (letter === 'e') run(() => chooseMode('energy'))
      else if (letter === 's') run(() => chooseMode('structure'))
      else if (letter === 'p') run(() => setDrawerOpen(!drawerOpen))
    }
  }
  let inspector
  if (multiNodes.length + multiGroups.length >= 2) {
    inspector = (
      <SelectionInspector
        nodes={multiNodes}
        groups={multiGroups}
        canvas={canvas}
        onChanged={reload}
        onGroupCreated={(group) => {
          choose({ kind: 'group', id: group.id })
          reload()
        }}
        onSelectivity={() => newSelectivity(multiNodes, multiGroups)}
        onEquilibrium={() => newEquilibrium(multiNodes, multiGroups)}
        onSinglePoint={setSinglePoint}
        onMerge={(pair) => setNodeMerge(pair)}
        onRenumbered={(node, derived) => {
          choose({ kind: 'node', id: node.id })
          reload()
          setNotice(
            derived
              ? `“${nodeName(node)}” is a new node with the matched atom order; the node it came from keeps its calculations.`
              : `“${nodeName(node)}” now has the matched atom order.`,
          )
        }}
        onLocalScanPath={(job) => {
          localJobs.refresh()
          setNotice(
            `A scan path from “${job.scan_path?.start_label ?? job.node_label}” to “${job.scan_path?.end_label ?? ''}” is running with ${job.level} on this computer; Local jobs shows how it goes, and it is put on the edge when it finishes.`,
          )
        }}
        onTsGuess={(job) => {
          localJobs.refresh()
          setNotice(
            `A TS guess between “${job.ts_guess?.start_label ?? job.node_label}” and “${job.ts_guess?.end_label ?? ''}” is running with ${job.level} on this computer; Local jobs shows how it goes.`,
          )
        }}
        onSettings={() => {
          setSettingsSection('local')
          setShowSettings(true)
        }}
        asked={asked}
      />
    )
  } else if (selectedNode) {
    inspector = (
      <NodeInspector
        key={selectedNode.id}
        node={selectedNode}
        canvas={canvas}
        refreshKey={refreshKey}
        onChanged={(node, message) => savedInInspector(selectedNode.id, node, message)}
        onSelect={(id) => selectNode(id, true)}
        onSelectGroup={selectGroup}
        onSelectBranch={selectBranch}
        onSelectTransition={selectEdge}
        onDeleted={cleared}
        onImport={() => setImportRequest({ targetId: selectedNode.id, files: [], position: null })}
        onDropFiles={(files) => setImportRequest({ targetId: selectedNode.id, files, position: null })}
        onRefresh={fetchRecords}
        isReference={referenceId === selectedNode.id}
        onUseAsReference={() => setReferenceId(selectedNode.id)}
        onEditNote={(noteId) => setNoteEditing(noteId ? { noteId } : { nodeId: selectedNode.id })}
        settings={settings}
        servers={remote?.enabled ? remote.servers.filter((s) => s.connected) : []}
        onIrc={() => setIrcNode(selectedNode.id)}
        onRefine={() => setRefineNode(selectedNode.id)}
        onMerge={selectedNode.kind === 'species' ? () => setNodeMerge([selectedNode, null]) : undefined}
        onFixMode={(job) => {
          localJobs.refresh()
          setNotice(
            `Fixing the imaginary mode of “${job.node_label}” with ${job.level} on this computer; Local jobs shows how it goes and offers Replace when it ends.`,
          )
        }}
        onSinglePoint={() => setSinglePoint([selectedNode.id])}
        onConformerSearch={() => setConformerNode(selectedNode.id)}
        onEditStructure={() => setEditingNode(selectedNode.id)}
        energy={canvasEnergy}
        levelLabel={levelLabel}
        asked={asked}
      />
    )
  } else if (selectedGroup) {
    inspector = (
      <GroupInspector
        key={selectedGroup.id}
        group={selectedGroup}
        canvas={canvas}
        onChanged={reload}
        onRemoved={cleared}
        onSelectNode={(id) => selectNode(id, true)}
        onSelectBranch={selectBranch}
        energy={{ view: shownView, typeName: shownType, settings }}
        onSinglePoint={setSinglePoint}
        asked={asked}
      />
    )
  } else if (selectedSub) {
    inspector = (
      <SubInspector
        key={selectedSub.id}
        sub={selectedSub}
        canvas={canvas}
        expanded={expanded.has(selectedSub.id)}
        onChanged={reload}
        onRemoved={cleared}
        onOpen={setCanvasId}
        onToggle={toggleGroup}
        onSelect={goTo}
        onMoveTo={(ids) => setSubDialog({ kind: 'move', ids })}
        asked={asked}
      />
    )
  } else if (selectedEdge) {
    inspector = (
      <TransitionInspector
        key={selectedEdge.id}
        transition={selectedEdge}
        canvas={canvas}
        settings={settings}
        refreshKey={refreshKey}
        onChanged={reload}
        onNotice={(text) => {
          reload()
          if (text) setNotice(text)
        }}
        onDeleted={cleared}
        onSelectNode={(id) => selectNode(id, true)}
        onSelectGroup={selectGroup}
        asked={asked}
      />
    )
  } else if (selectedBranch) {
    inspector = (
      <BranchInspector
        key={selectedBranch.id}
        branch={selectedBranch}
        canvas={canvas}
        onChanged={reload}
        onDeleted={cleared}
        onSelectNode={(id) => selectNode(id, true)}
        onSelectBranch={selectBranch}
        onArranged={() => {
          reload()
          const first = canvas.nodes.find((n) => n.branch_id === selectedBranch.id)
          if (first) focusOn(first.id)
        }}
      />
    )
  } else {
    // WF-10: with nothing selected, the side panel shows the resume overview.
    inspector = (
      <Overview
        canvas={canvas}
        refreshKey={refreshKey}
        labels={labels}
        names={names}
        onSelectNode={(id) => (canvas.groups.some((g) => g.id === id) ? selectGroup(id) : selectNode(id, true))}
        onSelectTransition={(id) => {
          selectEdge(id)
          const edge = canvas.transitions.find((t) => t.id === id)
          const source = edge && canvas.nodes.find((n) => n.id === edge.source_id)
          if (edge) focusOn(source?.group_id ?? edge.source_id)
        }}
        onSelectBranch={selectBranch}
      />
    )
  }

  return (
    <Displays hydrogens={settings?.hydrogens ?? 'all'} sterics={stericColours} scanEditor={openScanEditor}>
      <div className="app">
        {/* D180 (UI2): one app bar. The investigation's commands are in the menu on its name;
            the view tabs; then tools, the side-panel toggles, the sync chip and Settings. */}
        <header className="topbar appbar">
          <strong className="brand">
            <Icon name="hexagon" />
            Chembook3D
          </strong>
          <Menu
            label="Investigation"
            heading={investigation.name}
            className="investigation-menu"
            buttonClass="investigation"
            buttonLabel={`${investigation.name}, investigation menu`}
            title={investigation.folder}
            items={investigationItems}
          >
            <span className="investigation-name">{investigation.name}</span>
            <Icon name="chevron" />
          </Menu>
          <span className="vsep" />
          <nav className="tabs" aria-label="Views">
            <button aria-pressed={view === 'canvas'} onClick={() => setView('canvas')}>
              Canvas
            </button>
            <button aria-pressed={view === 'history'} onClick={() => setView('history')}>
              History
            </button>
            <button
              aria-pressed={view === 'analyses'}
              title="Selectivities, turnovers and conformer equilibria"
              onClick={() => setView('analyses')}
            >
              Analyses
            </button>
          </nav>
          {/* D184: the command palette, also opened by Ctrl K (⌘ K). Its name is its visible
              label, "Search…" (WCAG 2.5.3); the title describes it and aria-keyshortcuts
              gives the key, so the key's own text is left out of the name. */}
          <button
            className="command-search"
            onClick={() => setPalette(true)}
            title={`Search nodes, branches, steps and commands (${PALETTE_KEY})`}
            aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'}
          >
            <Icon name="search" />
            <span className="tb-label">Search…</span>
            <kbd aria-hidden="true">{PALETTE_KEY}</kbd>
          </button>
          <span className="spacer" />
          <button
            className="quiet"
            onClick={() => openScanEditor([])}
            title="Put several scans together into one path, without importing them (D135)"
          >
            <Icon name="wave" />
            <span className="tb-label">Scan editor</span>
          </button>
          {!investigation.playground && (
            <button
              className="quiet"
              onClick={() => setShowJobs(true)}
              title="Calculations handed to Claude Code cloud sessions (D93, D115)"
            >
              <Icon name="cloud" />
              <span className="tb-label">Cloud jobs</span>
            </button>
          )}
          <button
            className="quiet"
            onClick={() => setShowLocalJobs(true)}
            title="Calculations run on this computer, such as Refine geometry (D213)"
          >
            <Icon name="flask" />
            <span className="tb-label">{runningLocal ? `Local jobs · ${runningLocal} running` : 'Local jobs'}</span>
          </button>
          <span className="vsep" />
          <button
            className="quiet"
            aria-pressed={sideTab === 'claude'}
            onClick={() => setSideTab(sideTab === 'claude' ? null : 'claude')}
            title="Claude Code in a panel beside the notebook (D92)"
          >
            <Icon name="spark" />
            <span className="tb-label">Claude</span>
          </button>
          {remote?.enabled && (
            <button
              className="quiet"
              aria-pressed={sideTab !== null && sideTab !== 'claude'}
              onClick={() => {
                const first = remote.servers.find((s) => s.connected)
                setSideTab(sideTab !== null && sideTab !== 'claude' ? null : (first?.id ?? HPC))
              }}
              title="Log in to a cluster such as Saga: a terminal there, with files to and from its current directory (D122, D127)"
            >
              <Icon name="terminal" />
              <span className="tb-label">{hpcLabel(remote.servers)}</span>
            </button>
          )}
          <span className="vsep" />
          {!investigation.playground && (
            <SyncChip
              linked={investigation.linked}
              status={sync}
              busy={syncing}
              onSync={syncNow}
              onLink={() => setLinking(true)}
            />
          )}
          <button className="quiet icon-only" aria-label="Settings" title="Settings" onClick={() => openSettings()}>
            <Icon name="sliders" />
          </button>
        </header>
        {investigation.playground && (
          <PlaygroundBand
            playground={investigation.playground}
            onOpenOriginal={() => openFolder(investigation.playground!.original_folder)}
            onMerge={() => startMerge(investigation.folder)}
            onDetach={() => setDetaching(investigation.folder)}
            onDiscard={() => setDiscarding(investigation.folder)}
          />
        )}
        {investigation.playground && detachDialog}
        {merging && (
          <MergePlaygroundDialog
            folder={merging.folder}
            review={merging.review}
            onCancel={() => setMerging(null)}
            onMerged={merged}
          />
        )}
        {investigation.playground && discarding && (
          <DiscardPlaygroundDialog
            folder={discarding}
            onCancel={() => setDiscarding(null)}
            onDiscarded={() => discarded(true)}
          />
        )}
        {view === 'canvas' && workReady && (
          // D180: the canvas's own controls, in one row under the app bar.
          <div className="canvasbar">
            {openCanvas !== null && (
              // D193: where the open canvas is; each part opens that canvas.
              <>
                <nav className="crumbs" aria-label="Canvas">
                  <button className="quiet" onClick={() => setCanvasId(null)}>
                    Main canvas
                  </button>
                  {chainOf(subs, openCanvas).map((b) => (
                    <span key={b.id} className="crumb">
                      <Icon name="chevronright" />
                      <button
                        className="quiet"
                        aria-current={b.id === openCanvas ? 'location' : undefined}
                        onClick={() => setCanvasId(b.id)}
                      >
                        {subName(b)}
                      </button>
                    </span>
                  ))}
                </nav>
                <span className="vsep" />
              </>
            )}
            <div className="segmented" role="group" aria-label="Node view">
              <button aria-pressed={mode === 'compact'} onClick={() => chooseMode('compact')}>
                Compact
              </button>
              <button aria-pressed={mode === 'energy'} onClick={() => chooseMode('energy')}>
                Energy
              </button>
              <button aria-pressed={mode === 'structure'} onClick={() => chooseMode('structure')}>
                Structure
              </button>
            </div>
            <FilterMenu canvas={canvas} filters={filters} onChange={setFilters} />
            {(openProposals(canvas) > 0 || filters.review) && (
              <button
                className="quiet"
                aria-pressed={!!filters.review}
                title="Show only the edges Claude proposed that you have not accepted yet, and their nodes (D264)"
                onClick={() => setFilters({ ...filters, review: !filters.review })}
              >
                To review ({openProposals(canvas)})
              </button>
            )}
            <span className="vsep" />
            <div className="energy-select" role="group" aria-label="Energy view">
              <span className="lbl">Energies</span>
              <select
                aria-label="Level of theory"
                value={levelKey ?? ''}
                disabled={!levelOption}
                onChange={(event) => setEnergyLevel(event.target.value)}
              >
                {!levelOption && <option value="">No energies yet</option>}
                {energyOptions?.levels.map((l) => (
                  <option key={l.key} value={l.key}>
                    {l.label}
                  </option>
                ))}
              </select>
              <select
                aria-label="Energy type"
                value={shownType}
                disabled={!levelOption}
                onChange={(event) => setEnergyType(event.target.value as EnergyType)}
              >
                {(levelOption?.types ?? []).map((t) => (
                  <option key={t} value={t}>
                    {energyTypeName(
                      t,
                      energyOptions?.temperature,
                      energyOptions?.cutoff,
                      energyOptions?.standard_state,
                      levelOption?.job_temperatures,
                    )}
                  </option>
                ))}
              </select>
              {shownType === 'G' && <GModelBadge models={levelOption?.g_models} />}
              {energyOptions?.standard_state === '1 M' && (shownType === 'G' || shownType === 'G_qh') && (
                <span
                  className="badge"
                  title="Free energies are at the 1 M standard state: each node and free species includes RT ln(V_m / 1 L mol⁻¹) (Settings)"
                >
                  1 M
                </span>
              )}
              {levelOption?.bsse && (
                <label
                  className="check"
                  title="Add the BSSE of each node's counterpoise job at this level (the counterpoise correction, D161). Nodes without one are unchanged."
                >
                  <input type="checkbox" checked={withBsse} onChange={(event) => setWithBsse(event.target.checked)} />
                  <span>With BSSE</span>
                </label>
              )}
              {/* D160: W-TEMP and W-STDSTATE of the values shown */}
              <EnergyNotes notes={shownView?.notes} badges />
              <label className="check" title="Show ΔX on the arrows between nodes (FR-CAN-03)">
                <input
                  type="checkbox"
                  checked={edgeEnergies}
                  onChange={(event) => setEdgeEnergies(event.target.checked)}
                />
                <span>Show on arrows</span>
              </label>
            </div>
            <span className="spacer" />
            {/* Fit and Export: drawn here by the canvas (CanvasPane's tools) */}
            <div className="canvasbar-tools" ref={setCanvasTools} />
            <span className="vsep" />
            <button className="quiet" aria-pressed={drawerOpen} onClick={() => setDrawerOpen(!drawerOpen)}>
              <Icon name="bottompanel" />
              <span className="tb-label">Profile and table</span>
            </button>
          </div>
        )}
        {shuttingDown && <ShutDownDialog onClose={() => setShuttingDown(false)} />}
        <LaunchNotices />
        {(error || notice) && (
          <div className={error ? 'banner error' : 'banner'} role={error ? 'alert' : 'status'}>
            {error ?? notice}
            <button className="link" onClick={() => (error ? setError(null) : setNotice(null))}>
              Dismiss
            </button>
          </div>
        )}
        {archiveOffer && (
          <div className="banner" role="status">
            The terminal wrote an archive report. Open the Archive window to check it and apply it.
            <button
              onClick={() => {
                setArchiving({ server: archiveOffer.server, run: archiveOffer.run })
                setArchiveOffer(null)
              }}
            >
              Open Apply report
            </button>
            <button className="link" onClick={() => setArchiveOffer(null)}>
              Dismiss
            </button>
          </div>
        )}
        <div className="app-body">
        {!workReady ? (
          <div className="work-column" aria-busy="true" />
        ) : view === 'canvas' ? (
          <div className="work-column">
            <div className="workspace">
              <Outline
                canvas={canvas}
                selectedNodeId={selection?.kind === 'node' ? selection.id : null}
                selectedBranchId={selection?.kind === 'branch' ? selection.id : null}
                openCanvas={openCanvas}
                onOpenCanvas={(id) => {
                  setView('canvas')
                  setCanvasId(id)
                }}
                onSelectNode={(id) => selectNode(id, true)}
                onToggleNode={toggleNode}
                selectedNodeIds={multi}
                onSelectBranch={selectBranch}
                onAdd={() => addNode()}
                onImport={() => setImportRequest({ targetId: null, files: [], position: null })}
                onAddSpecies={addSpecies}
                onImportSpecies={() => setImportRequest({ targetId: null, files: [], position: null, species: true })}
                onChanged={(branchId) => {
                  reload()
                  if (branchId) selectBranch(branchId)
                }}
              />
              <ReactFlowProvider>
                <CanvasPane
                  data={canvas}
                  mode={mode}
                  energy={canvasEnergy}
                  filters={filters}
                  selection={canvasSelection}
                  multi={multi}
                  focus={focus}
                  onFocused={clearFocus}
                  expanded={expanded}
                  canvasId={openCanvas}
                  onOpenSub={setCanvasId}
                  onOpenRecord={canvasHandlers.openRecord}
                  onToggleGroup={toggleGroup}
                  onGroupLayout={setGroupLayout}
                  onGroupOrder={orderGroup}
                  onSelect={canvasHandlers.select}
                  onMultiSelect={setMulti}
                  onToggleNode={canvasHandlers.toggleNode}
                  onConnect={canvasHandlers.connect}
                  onMoveEnds={canvasHandlers.moveEnds}
                  onAddNode={canvasHandlers.addNode}
                  onImport={canvasHandlers.importFiles}
                  onDropFiles={canvasHandlers.dropFiles}
                  onPositions={canvasHandlers.dragged}
                  onTidy={canvasHandlers.tidy}
                  springLayout={springLayout}
                  onUndoTidy={tidyUndo ? canvasHandlers.undoTidy : undefined}
                  groupsToOpen={shownGroups.length ? groupsToOpen : undefined}
                  onGroupsOpen={canvasHandlers.setGroupsOpen}
                  onError={canvasHandlers.error}
                  onImage={canvasHandlers.image}
                  onOpenNote={openNote}
                  onLayoutNote={layoutNote}
                  tools={canvasTools}
                  onContextMenu={openMenu}
                  asked={asked}
                />
              </ReactFlowProvider>
              <div
                className="splitter"
                role="separator"
                aria-orientation="vertical"
                aria-label="Resize inspector"
                onPointerDown={(event) => {
                  resizing.current = { x: event.clientX, width: inspectorWidth }
                  event.currentTarget.setPointerCapture(event.pointerId)
                }}
                onPointerMove={(event) => {
                  if (!resizing.current) return
                  const width = resizing.current.width - (event.clientX - resizing.current.x)
                  setInspectorWidth(Math.min(1100, Math.max(340, width)))
                }}
                onPointerUp={() => (resizing.current = null)}
              />
              <main className="side" style={{ width: inspectorWidth }}>
                {inspector}
              </main>
            </div>
            <div hidden={!drawerOpen}>
              <EnergyDrawer
                canvas={canvas}
                settings={settings}
                level={levelKey}
                levelLabel={levelLabel}
                bsse={bsse}
                type={shownType}
                referenceId={referenceId}
                selectedId={selection && selection.kind !== 'edge' && selection.kind !== 'branch' ? selection.id : null}
                refreshKey={refreshKey}
                onPathsChange={drawerShown}
                key={drawerKey}
                saved={drawerView ?? undefined}
                onViewChange={setDrawerView}
                onFigure={canvasHandlers.figure}
                investigationName={investigation.name}
                onTurnover={newTurnover}
                onSelectNode={(id) => (canvas.groups.some((g) => g.id === id) ? selectGroup(id) : selectNode(id, true))}
                onSettings={setSettings}
                asked={asked}
                open={drawerOpen}
              />
            </div>
          </div>
        ) : view === 'analyses' ? (
          <AnalysesView
            key={openAnalysis ?? ''}
            canvas={canvas}
            settings={settings}
            energyOptions={energyOptions}
            defaultLevel={levelKey}
            refreshKey={refreshKey}
            openId={openAnalysis}
            onSelectNode={(id) => selectNode(id, true)}
            onChanged={reload}
            onOpenProfile={(id) => {
              // D190: the drawer starts anew on that profile, open below the canvas.
              setDrawerView((current) => ({ tab: current?.tab ?? 'profile', profile_id: id }))
              setDrawerKey((k) => k + 1)
              setDrawerOpen(true)
              setView('canvas')
            }}
            asked={asked}
          />
        ) : (
          <main className="main history-view">
            <h2>Investigation history</h2>
            <HistoryList
              entries={history}
              labels={labels}
              names={names}
              onSelect={(id) => selectNode(id, true)}
              onUndo={setUndoing}
              older={{ asked: historyAsked, ask: setHistoryAsked }}
            />
            {undoing && undoing.undo !== 'merge' && undoing.undo !== 'node_merge' && undoing.undo !== 'archive' && (
              <UndoImportDialog
                entry={undoing}
                onClose={() => setUndoing(null)}
                onDone={() => {
                  setUndoing(null)
                  reload()
                }}
              />
            )}
            {undoing && undoing.undo === 'merge' && (
              <UndoMergeDialog entry={undoing} onClose={() => setUndoing(null)} onDone={mergeUndone} />
            )}
            {undoing && undoing.undo === 'archive' && (
              <UndoArchiveDialog
                entry={undoing}
                onClose={() => setUndoing(null)}
                onDone={() => {
                  setUndoing(null)
                  reload()
                  setNotice('Undid the archive report: the outputs have their old origins again.')
                }}
              />
            )}
            {undoing && undoing.undo === 'node_merge' && (
              <UndoNodeMergeDialog
                entry={undoing}
                onClose={() => setUndoing(null)}
                onDone={(result) => {
                  setUndoing(null)
                  reload()
                  setNotice(`Undid the merge: “${result.from_label}” is back.`)
                }}
              />
            )}
          </main>
        )}
          <SidePanel
            key={investigation.folder}
            tab={sideTab}
            onTab={setSideTab}
            remote={remote}
            onRemoteChanged={loadRemote}
            onImportFrom={setRemoteFiles}
            onInspect={inspect}
            onScanEditor={openScanEditor}
            onArchive={(server) => setArchiving({ server: server.id, run: null })}
            onArchiveReport={(server, path) =>
              void api.archiveState().then(
                (found) => setArchiveOffer({ server, run: runOfReport(found.runs, server, path)?.id ?? null }),
                () => setArchiveOffer({ server, run: null }),
              )
            }
            onCwd={followCwd}
            playground={investigation.playground != null}
            onPlaygroundFirst={(job_limit, cloud, saga_jobs) =>
              makePlayground(investigation.folder, null, false, false, { job_limit, cloud, saga_jobs })
            }
            build={buildRun?.folder === investigation.folder ? buildRun : null}
            onBuildTaken={() => setBuildRun(null)}
            onBuildMechanism={() => setBuilding(true)}
          />
          {building && (
            <BuildMechanismDialog
              playground={investigation.playground != null}
              onCancel={() => setBuilding(false)}
              onStart={startBuild}
            />
          )}
        </div>
        {dialogs}
        <KeyListener onKey={onKey} />
        {menu && (
          <ContextMenu
            key={`${menu.x},${menu.y}`}
            x={menu.x}
            y={menu.y}
            content={menuContent}
            onClose={() => setMenu(null)}
          />
        )}
        {palette && (
          <CommandPalette build={paletteEntries} onClose={() => setPalette(false)} onShortcuts={() => setShortcuts(true)} />
        )}
        {shortcuts && <ShortcutsDialog onClose={() => setShortcuts(false)} />}
      </div>
    </Displays>
  )
}

export default App
