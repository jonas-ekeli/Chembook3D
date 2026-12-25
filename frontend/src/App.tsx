import { ReactFlowProvider } from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import {
  api,
  HISTORY_PAGE,
  ApiError,
  setInvestigationIdentity,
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
  type PlaygroundRow,
  type Node,
  type Note,
  type NoteLayout,
  type LocalJob,
  type ScanEditorTarget,
  type RemoteStatus,
  type Settings,
  type SubInvestigation,
  type TransitionSides,
  type SyncStatus,
  type ViewState,
} from './api'
import { pathwayLabels, pathwayLegend } from './profileStyle'
import { AppBar } from './components/AppBar'
import { AppDialogs } from './components/AppDialogs'
import { CanvasBar } from './components/CanvasBar'
import { InspectorPane } from './components/InspectorPane'
import { useDialogs, type LockPrompt, type Show, type Windows } from './dialogs'
import { NO_FILTERS, type Filters, type Selection, type ViewMode } from './canvasView'
import { canvasOf, subsOf, transitionCanvas, visibleCanvases } from './subCanvas'
import { useScanPathImports } from './cloudJobs'
import { UndoNodeMergeDialog } from './components/MergeNodesDialog'
import { scanText, tsCheckText, useLocalJobs } from './localJobs'
import { CanvasPane, type CanvasEnergy, type CanvasContextMenu, type TidySides } from './components/Canvas'
import { EnergyDrawer, type DrawerPath, type DrawerView } from './components/EnergyDrawer'
import type { BuildSide, CanvasBuild } from './canvasBuild'
import { downloadBlob, errorText } from './util'
import { SavedPositions, withPositions } from './savedPositions'
import { BuildDialog, type BuildKind } from './components/BuildMechanism'
import type { BuildRun } from './components/ClaudePanel'
import { HistoryList } from './components/HistoryList'
import { UndoImportDialog } from './components/UndoImportDialog'
import { UndoArchiveDialog } from './components/ArchiveWindow'
import { runOfReport } from './archive'
import { OpenScanEditor } from './scanEditor'
import {
  DetachPlaygroundDialog,
  DiscardPlaygroundDialog,
  MergePlaygroundDialog,
  UndoMergeDialog,
  NewPlaygroundDialog,
  PlaygroundBand,
} from './components/Playgrounds'
import { Outline } from './components/Outline'
import { AnalysesView } from './components/Analyses'
import { SidePanel, type SideTab } from './components/SidePanel'
import { LaunchNotices, ShutDownDialog } from './components/ShutDown'
import { isShuttingDown } from './lifecycle'
import { StartPage } from './components/StartPage'
import type { MenuItem } from './components/MoreMenu'
import type { Positions, TidyBox, TidyLink } from './tidy'
import { ContextMenu } from './components/ContextMenu'
import { CommandPalette, KeyListener, ShortcutsDialog } from './components/CommandPalette'
import {
  dialogOpen,
  isPaletteKey,
  MAC,
  request,
  typingIn,
  type Request,
} from './commands'
import { useLive } from './live'
import { usePageCommands, type PageResult } from './pageCommands'
import type { HydrogenMode } from './chem'
import { nodeName, recordNames } from './names'
import { HydrogenDisplay, StericColourSetting, type StericColours } from './display'
import { setTheme } from './theme'
import { useStable } from './stable'
import {
  investigationItems,
  menuContent,
  nodeOrSpeciesName,
  type InspectorSelection,
  type MenuContext,
  type PlaceEntry,
  type Placing,
} from './appMenus'
import { paletteEntries, type PaletteContext } from './paletteEntries'

const EMPTY_CANVAS: Canvas = { nodes: [], species: [], steps: [], branches: [], transitions: [], groups: [], notes: [] }

/** What fills the page beside the side panel. */
type View = 'canvas' | 'history' | 'analyses'

type Point = { x: number; y: number }

type Figure = { name: string; blob: Blob } | { error: string }

function readMode(): ViewMode {
  try {
    const stored = localStorage.getItem('chembook3d.mode')
    return stored === 'structure' || stored === 'energy' ? stored : 'compact'
  } catch {
    return 'compact'
  }
}

// ---------------------------------------------------------------------------------------------
// The open investigation, its messages and its settings

/** The line under the top bar: an error, or else a notice. */
function useMessages() {
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  return { error, setError, notice, setNotice }
}

/** The settings, with what follows from them for the whole page: the theme and the steric maps'
 * colours. */
function useSettings(setError: (error: string) => void) {
  const [settings, setSettings] = useState<Settings | null>(null)
  // D84: The steric maps' colours are changed from the settings or beside any map.
  const stericColours = useMemo(
    () => ({
      colours: settings?.steric_colours ?? 'blue',
      setColours: (steric_colours: StericColours) => {
        api.saveSettings({ steric_colours }).then(setSettings, (err: unknown) => setError(errorText(err)))
      },
    }),
    [settings?.steric_colours, setError],
  )
  // D185: The theme follows the setting once it has loaded (index.html set it from its mirror).
  const themeChoice = settings?.theme
  useEffect(() => {
    if (themeChoice) setTheme(themeChoice)
  }, [themeChoice])
  return { settings, setSettings, stericColours }
}

/** Which investigation the page shows: undefined until the backend has answered, null for the
 * start page. */
function useShownInvestigation() {
  const [investigation, setInvestigation] = useState<Investigation | null | undefined>(undefined)
  // The same folder as a ref, and a count of switches: answers to requests made for another
  // investigation are dropped by comparing with these.
  const identity = useRef<string | null | undefined>(undefined)
  const identityVersion = useRef(0)
  // D105: Counts the investigations shown; the view is restored once for each, and saved only after
  // that, so the defaults shown while it loads never overwrite what was remembered.
  const [shown, setShown] = useState(0)
  return { investigation, setInvestigation, identity, identityVersion, shown, setShown }
}

/** D71: Where the Git sync of a linked investigation stands, and whether it is running. */
function useSync() {
  const [sync, setSync] = useState<SyncStatus | null>(null)
  const [syncing, setSyncing] = useState(false)
  return { sync, setSync, syncing, setSyncing }
}

// ---------------------------------------------------------------------------------------------
// What is looked at: the view, the selection, the energies and the drawer

/** How the investigation is looked at: which view, which canvas, how cards are drawn, what is
 * filtered out and which boxes are expanded. */
function useViewChoices() {
  const [view, setView] = useState<View>('canvas')
  // D83, D86: The selectivity or turnover to show when the Analyses view opens.
  const [openAnalysis, setOpenAnalysis] = useState<string | null>(null)
  const [mode, setMode] = useState<ViewMode>(readMode)
  const [filters, setFilters] = useState<Filters>(NO_FILTERS)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  // D193: The sub-investigation whose canvas is open (none: the main canvas).
  const [canvasId, setCanvasId] = useState<string | null>(null)

  const chooseMode = (next: ViewMode) => {
    setMode(next)
    try {
      localStorage.setItem('chembook3d.mode', next)
    } catch {
      // per-browser convenience only
    }
  }
  const toggleGroup = useCallback((id: string) => {
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])
  /** For a switch of investigation; the card mode is the browser's, so it stays. */
  const reset = () => {
    setCanvasId(null)
    setOpenAnalysis(null)
    setFilters(NO_FILTERS)
    setExpanded(new Set())
    setView('canvas')
  }
  return {
    view, setView, openAnalysis, setOpenAnalysis, mode, chooseMode, filters, setFilters, expanded, setExpanded,
    toggleGroup, canvasId, setCanvasId, reset,
  }
}

/** What is selected on the canvas, what the canvas is asked to centre on, and what a menu asked
 * of a panel. */
function useSelection(show: Show, setNotice: (notice: string | null) => void) {
  const [selection, setSelection] = useState<InspectorSelection>(null)
  const [multi, setMulti] = useState<string[]>([])
  // One thing is shown in the inspector; choosing it ends any multi-selection.
  const choose = (next: InspectorSelection) => {
    setSelection(next)
    setMulti([])
  }
  const [focus, setFocus] = useState<{ id: string; n: number } | null>(null)
  // Centre the canvas on a card; the count makes a repeat on the same card a new request.
  const focusOn = (id: string) => setFocus((current) => ({ id, n: (current?.n ?? 0) + 1 }))
  // Done with, so a canvas drawn again later keeps the view it remembers.
  const clearFocus = useCallback(() => setFocus(null), [])
  // D184: The action a menu asked of the panel that holds it.
  const [asked, setAsked] = useState<Request | null>(null)
  const ask = (target: string, action: string) => setAsked(request(target, action))
  // A right-click selects what it is on, as a click does, and opens its menu; on a node or
  // group of a multi-selection it keeps the selection and offers the selection's actions.
  const openMenu: CanvasContextMenu = useCallback(
    (target, point) => {
      setNotice(null)
      if (target.kind === 'node' || target.kind === 'group' || target.kind === 'sub') {
        if (multi.length >= 2 && multi.includes(target.id)) {
          show('menu', { ...point, target: { kind: 'selection' } })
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
      show('menu', { ...point, target })
    },
    [multi, show, setNotice],
  )
  /** For a switch of investigation. */
  const reset = () => {
    setAsked(null)
    choose(null)
  }
  return {
    selection, setSelection, multi, setMulti, choose, focus, focusOn, clearFocus, asked, ask, openMenu, reset,
  }
}

/** FR-EN-01, EN-2, INV-5: The energy view's choices (one level and one energy type for the whole view), and what was
 * fetched for them. */
function useEnergyChoices() {
  const [energyOptions, setEnergyOptions] = useState<EnergyOptions | null>(null)
  const [energyLevel, setEnergyLevel] = useState<string | null>(null)
  const [energyType, setEnergyType] = useState<EnergyType>('G')
  const [energyView, setEnergyView] = useState<EnergyView | null>(null)
  const [edgeEnergies, setEdgeEnergies] = useState(true)
  // D161: Add each node's counterpoise BSSE at the level; off by default and never remembered.
  const [withBsse, setWithBsse] = useState(false)
  const [referenceId, setReferenceId] = useState<string | null>(null)
  /** For a switch of investigation; the type and the two switches stay. */
  const reset = () => {
    setEnergyView(null)
    setEnergyOptions(null)
    setEnergyLevel(null)
    setReferenceId(null)
  }
  return {
    energyOptions, setEnergyOptions, energyLevel, setEnergyLevel, energyType, setEnergyType, energyView, setEnergyView,
    edgeEnergies, setEdgeEnergies, withBsse, setWithBsse, referenceId, setReferenceId, reset,
  }
}

/** D32: The chosen level, or else the first with G (free energy is preferred), or else the first. */
function chosenLevel(options: EnergyOptions | null, key: string | null) {
  return (
    options?.levels.find((level) => level.key === key) ??
    options?.levels.find((level) => level.types.includes('G')) ??
    options?.levels[0] ??
    null
  )
}

/** The chosen energy type if the level has it, or else G, or else the level's first. */
function typeAtLevel(level: EnergyOptions['levels'][number] | null, chosen: EnergyType): EnergyType {
  if (!level || level.types.includes(chosen)) return chosen
  return level.types.includes('G') ? 'G' : level.types[0]
}

/** INV-5: The fetched energy view, if it is the one for the current choice: never another's numbers. */
function matchingView(view: EnergyView | null, levelKey: string | null, type: EnergyType, bsse: boolean) {
  return view && levelKey && view.level === levelKey && view.type === type && !!view.bsse === bsse ? view : null
}

/** What is actually shown, from the choices and what the investigation offers. */
function shownEnergies(choices: ReturnType<typeof useEnergyChoices>) {
  const levelOption = chosenLevel(choices.energyOptions, choices.energyLevel)
  const shownType = typeAtLevel(levelOption, choices.energyType)
  const levelKey = levelOption?.key ?? null
  const bsse = choices.withBsse && !!levelOption?.bsse
  const levelLabel = levelOption ? levelOption.label + (bsse ? ' with BSSE' : '') : ''
  const shownView = matchingView(choices.energyView, levelKey, shownType, bsse)
  return { levelOption, shownType, levelKey, bsse, levelLabel, shownView }
}

/** The energy drawer below the canvas: whether it is open, what it shows, and `drawerKey`, which
 * starts it anew from `drawerView`. */
function useDrawer() {
  const [drawerOpen, setDrawerOpen] = useState(false)
  // D79, A30: The read-only copy exports the drawer's pathways, or one per branch.
  const [drawerPaths, setDrawerPaths] = useState<DrawerPath[]>([])
  // D205: The reference of the drawer's open profile, apart from the node cards' `referenceId`.
  const [drawerReference, setDrawerReference] = useState<string | null>(null)
  const drawerShown = useCallback((paths: DrawerPath[], reference: string | null) => {
    setDrawerPaths(paths)
    setDrawerReference(reference)
  }, [])
  // D105: The drawer's tab and pathways, kept here so they outlast the drawer (History, Analyses) and
  // are remembered in the investigation.
  const [drawerView, setDrawerView] = useState<DrawerView | null>(null)
  const [drawerKey, setDrawerKey] = useState(0)
  // D344: the pathway being built in the drawer, marked on the canvas.
  const [building, setBuilding] = useState<CanvasBuild | null>(null)
  // A247: the nodes of the pathway the next drawer is to go on building.
  const [resumeBuild, setResumeBuild] = useState<string[]>()
  const restart = (building?: string[]) => {
    setResumeBuild(building)
    setDrawerKey((key) => key + 1)
  }
  /** Claude's change to the saved profiles: the pathway being built stays so. A second change
   * before the new drawer has read them finds `building` empty, so the last one is kept. */
  const restartBuilding = () => restart(building?.pathway?.ids ?? resumeBuild)
  /** Starts the drawer anew on another tab or saved profile. */
  const restartOn = (change: (current: DrawerView | null) => DrawerView) => {
    setDrawerView(change)
    restart()
  }
  /** For a switch of investigation. */
  const reset = () => {
    setDrawerPaths([])
    setDrawerReference(null)
    setDrawerOpen(false)
    setDrawerView(null)
    restart()
  }
  return {
    drawerOpen, setDrawerOpen, drawerPaths, drawerReference, drawerShown, drawerView, setDrawerView, drawerKey,
    setDrawerKey, restart, restartOn, reset, building, setBuilding, restartBuilding, resumeBuild, setResumeBuild,
  }
}

/** The parts of the page around the canvas: the toolbar slot, the inspector's width and the side
 * panel's tab. */
function usePanels() {
  const [canvasTools, setCanvasTools] = useState<HTMLDivElement | null>(null) // Fit and Export, D180
  const [inspectorWidth, setInspectorWidth] = useState(520)
  // Where the splitter was grabbed, while it is dragged.
  const resizing = useRef<{ x: number; width: number } | null>(null)
  // D92, D122: The side panel's tab (Claude or an SSH server), or null when it is hidden.
  const [sideTab, setSideTab] = useState<SideTab | null>(null)
  return { canvasTools, setCanvasTools, inspectorWidth, setInspectorWidth, resizing, sideTab, setSideTab }
}

/** The SSH servers and where each one's terminal stands. */
function useRemote() {
  const [remote, setRemote] = useState<RemoteStatus | null>(null)
  const loadRemote = useCallback(() => api.remoteStatus().then(setRemote, () => undefined), [])
  // D122: A cd in a server's terminal: Send to and Import from here follow it without a reload.
  const followCwd = useCallback(
    (id: string, cwd: string | null) =>
      setRemote(
        (current) =>
          current && {
            ...current,
            servers: current.servers.map((server) => (server.id === id ? { ...server, cwd } : server)),
          },
      ),
    [],
  )
  useEffect(() => {
    void loadRemote()
  }, [loadRemote])
  return { remote, loadRemote, followCwd }
}

// ---------------------------------------------------------------------------------------------
// Where a node or group fits on the drawer's pathways

/** The node or group the menu (or the palette) is on, if it can be put on a pathway. */
function placeTargetOf(windows: Windows, selection: InspectorSelection, canvas: Canvas): string | null {
  const target = windows.menu?.target
  let id: string | null | undefined = null
  if (target) {
    if (target.kind === 'node' || target.kind === 'group') id = target.id
  } else if (windows.palette) {
    id = selection?.id
  }
  if (!id) return null
  const node = canvas.nodes.find((n) => n.id === id)
  const fits = node ? node.kind !== 'species' : canvas.groups.some((g) => g.id === id)
  return fits ? id : null
}

/** The menu's entries for where the target fits: after or before each pathway, or why not. */
function placeEntries(
  canvas: Canvas,
  pathways: { ids: string[]; branch_id?: string | null }[],
  places: Awaited<ReturnType<typeof api.pathwayPlacements>>,
): PlaceEntry[] {
  const labels = pathwayLabels(canvas)
  const branches = new Map(canvas.branches.map((b) => [b.id, b]))
  return places.flatMap((place, at): PlaceEntry[] => {
    const ids = pathways[at].ids
    const name = pathwayLegend(canvas, branches, labels, ids, pathways[at].branch_id, at).name
    const where = { at, why: null }
    if (!place.after && !place.before)
      return [{ label: `Add to ${name}`, side: null, at, why: place.why ?? 'It does not fit' }]
    return [
      place.after && { ...where, label: `After ${labels.get(ids.at(-1)!)} in ${name}`, side: 'after' as const },
      place.before && { ...where, label: `Before ${labels.get(ids[0])} in ${name}`, side: 'before' as const },
    ].filter((entry) => !!entry)
  })
}

/** D314 (d): Asks, when a menu or the palette opens on a record, where it fits on the pathways of the
 * profile the drawer has open; `entries` is null while asking. */
function usePathwayPlacing(target: string | null, profileOpen: string | null, canvas: Canvas) {
  const [placing, setPlacing] = useState<Placing | null>(null)
  useEffect(() => {
    if (!target) return
    let current = true
    api
      .energyProfiles()
      .then(async (found) => {
        const profile = found.find((p) => p.id === profileOpen) ?? found[0]
        const pathways = profile?.paths ?? []
        const places = pathways.length
          ? await api.pathwayPlacements(
              pathways.map((p) => ({ path: p.ids, branch_id: p.branch_id })),
              target,
            )
          : []
        const entries = placeEntries(canvas, pathways, places)
        if (current) setPlacing({ id: target, profile: profile?.id ?? null, entries })
      })
      .catch(() => current && setPlacing({ id: target, profile: null, entries: [] }))
    return () => {
      current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- when the menu opens on a record, not on every canvas change
  }, [target, profileOpen])
  return { placing, setPlacing }
}

// ---------------------------------------------------------------------------------------------
// The remembered view

type RememberedViewParts = {
  shownInvestigation: ReturnType<typeof useShownInvestigation>
  views: ReturnType<typeof useViewChoices>
  energy: ReturnType<typeof useEnergyChoices>
  drawer: ReturnType<typeof useDrawer>
}

/** D105: Opens an investigation on what it showed when it was last used, then remembers every change. */
function useRememberedView({ shownInvestigation, views, energy, drawer }: RememberedViewParts) {
  const { investigation, identityVersion, shown } = shownInvestigation
  const { filters, setFilters, expanded, setExpanded, canvasId, setCanvasId } = views
  const { energyLevel, setEnergyLevel, energyType, setEnergyType, referenceId, setReferenceId } = energy
  const { edgeEnergies, setEdgeEnergies } = energy
  const { drawerOpen, setDrawerOpen, drawerView, setDrawerView, setDrawerKey } = drawer
  // The investigation shown whose view has been restored: until then the canvas and the drawer
  // are not drawn, so nothing clicked or chosen before the saved view arrives is overwritten
  // by it (a slow answer used to close the drawer just opened and drop its new pathway).
  const [viewRestored, setViewRestored] = useState(0)
  const restored = useRef<number | null>(null)
  // What was saved last; null until the restored view has been seen, which is not saved again.
  // D71: Opening an investigation must not change its database (nothing new to sync).
  const lastSaved = useRef<string | null>(null)

  // Records deleted since are left out by the backend; a level or type no longer offered falls
  // back as usual.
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
      setDrawerKey((key) => key + 1)
      done(null)
    }, () => done(''))
    return () => {
      current = false
    }
    // Only a new investigation shown runs this: the refs and setters never change.
  }, [
    shownFolder, shown, identityVersion, setEnergyLevel, setEnergyType, setReferenceId, setEdgeEnergies, setFilters,
    setExpanded, setCanvasId, setDrawerOpen, setDrawerView, setDrawerKey,
  ])

  // D105: Every change to these is remembered at once, one save after the other.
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
  }, [shownFolder, shown, energyLevel, energyType, referenceId, edgeEnergies, filters, expanded, canvasId, drawerOpen, drawerView, identityVersion])

  /** For a switch of investigation: nothing is saved until the next one's view is restored. */
  const forget = () => {
    restored.current = null
    lastSaved.current = null
  }
  return { viewRestored, shownFolder, forget }
}

// ---------------------------------------------------------------------------------------------
// Loading the investigation's records and energies

/** The records on the canvas, and what keeps a late answer from putting older ones back. */
function useCanvasRecords() {
  const [canvas, setCanvas] = useState<Canvas>(EMPTY_CANVAS)
  // D221: whether the open investigation's canvas has arrived. Until it has, the canvas and the drawer
  // are not drawn: against the empty canvas, every pathway of a saved profile that arrived first
  // would be listed as one that lost a node.
  const [canvasIn, setCanvasIn] = useState(false)
  // Counts reloads, so that panels which fetch on their own fetch again.
  const [refreshKey, setRefreshKey] = useState(0)
  // Answers to earlier fetches can arrive after later ones (slow runners, a large import); only
  // the latest is shown, or a stale canvas without a just-created node would drop its inspector.
  const fetched = useRef(0)
  // Cards moved here that a canvas fetched before their save was in would put back.
  const savedPositions = useRef(new SavedPositions())
  /** For a switch of investigation. */
  const reset = () => {
    fetched.current += 1
    savedPositions.current.clear()
    setCanvas(EMPTY_CANVAS)
    setCanvasIn(false)
  }
  return { canvas, setCanvas, canvasIn, setCanvasIn, refreshKey, setRefreshKey, fetched, savedPositions, reset }
}

/** Fetches the energy view for the choice as last rendered (`viewChoice`, set by an effect). */
function useEnergyViewLoader(
  identityVersion: RefObject<number>,
  setEnergyView: (view: EnergyView) => void,
  setError: (error: string) => void,
) {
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
  }, [identityVersion, setEnergyView, setError])
  return { viewChoice, viewFetched, loadView }
}

type RecordFetchingParts = {
  shownInvestigation: ReturnType<typeof useShownInvestigation>
  records: ReturnType<typeof useCanvasRecords>
  loadView: () => void
  setEnergyOptions: (options: EnergyOptions) => void
  setError: (error: string) => void
}

/** `fetchRecords` fetches the canvas and energies again; `reload` also tells the panels to. */
function useRecordFetching({ shownInvestigation, records, loadView, setEnergyOptions, setError }: RecordFetchingParts) {
  const { investigation, identityVersion } = shownInvestigation
  const { setCanvas, setCanvasIn, setRefreshKey, fetched, savedPositions } = records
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
  }, [investigation, loadView, identityVersion, fetched, savedPositions, setCanvas, setCanvasIn, setEnergyOptions, setError])

  const reload = () => {
    fetchRecords()
    setRefreshKey((key) => key + 1)
  }
  return { fetchRecords, reload }
}

/** The investigation's history, only fetched while it is shown, again whenever the canvas was
 * fetched anew. */
function useHistory(
  shownInvestigation: ReturnType<typeof useShownInvestigation>,
  view: View,
  canvas: Canvas,
  setError: (error: string) => void,
) {
  const { investigation, identityVersion } = shownInvestigation
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [historyAsked, setHistoryAsked] = useState(HISTORY_PAGE) // how many entries are asked for, D330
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
  }, [investigation, view, canvas, historyAsked, identityVersion, setError])
  /** For a switch of investigation. */
  const reset = () => {
    setHistory([])
    setHistoryAsked(HISTORY_PAGE)
  }
  return { history, historyAsked, setHistoryAsked, reset }
}

/** Fetches the energy view when the choice changes, and everything when an investigation opens. */
function useFetchOnChange(
  loader: ReturnType<typeof useEnergyViewLoader>,
  shown: ReturnType<typeof shownEnergies>,
  referenceId: string | null,
  fetchRecords: () => void,
) {
  const { viewChoice, loadView } = loader
  const { levelKey, shownType, bsse } = shown
  // Also fetched by `fetchRecords` after every change to the records.
  useEffect(() => {
    viewChoice.current = { levelKey, shownType, referenceId, bsse }
    loadView()
  }, [levelKey, shownType, referenceId, bsse, loadView, viewChoice])

  // After the effect above, so a newly opened investigation never asks for the last one's level.
  useEffect(fetchRecords, [fetchRecords])
}

// ---------------------------------------------------------------------------------------------
// Positions on the canvas, Tidy and its undo

/** D226: What was asked of the canvas (a Tidy, an image) or the drawer (a figure) on Claude's behalf,
 * waiting for how it went. */
function useCanvasRequests(ask: (target: string, action: string) => void, setError: (error: string) => void) {
  const canvasAsked = useRef<{ done: (result: PageResult) => void; failed: (message: string) => void } | null>(null)
  const askCanvas = (action: string) =>
    new Promise<PageResult>((resolve, reject) => {
      canvasAsked.current?.failed('Something else was asked of the canvas')
      canvasAsked.current = { done: resolve, failed: (message) => reject(new Error(message)) }
      ask('canvas', action)
    })
  /** Whoever waits for the canvas, who is then no longer waiting. */
  const takeWaiting = () => {
    const waiting = canvasAsked.current
    canvasAsked.current = null
    return waiting
  }
  const canvasImage = (name: string, url: string) => {
    canvasAsked.current?.done({ name, url })
    canvasAsked.current = null
  }
  const canvasError = (message: string) => {
    setError(message)
    canvasAsked.current?.failed(message)
    canvasAsked.current = null
  }
  // The same for the profile figure, made by the drawer.
  const figureAsked = useRef<((figure: Figure) => void) | null>(null)
  const askFigure = (format: string) =>
    new Promise<Figure>((resolve) => {
      figureAsked.current?.({ error: 'Another figure was asked for' })
      figureAsked.current = resolve
      ask('drawer', `figure:${format}`)
    })
  const figureMade = (figure: Figure) => {
    figureAsked.current?.(figure)
    figureAsked.current = null
  }
  return { askCanvas, takeWaiting, canvasImage, canvasError, askFigure, figureMade }
}

type TidyingParts = {
  shownFolder: string | null
  openCanvas: string | null
  records: ReturnType<typeof useCanvasRecords>
  requests: ReturnType<typeof useCanvasRequests>
  settings: Settings | null
  setError: (error: string) => void
  setNotice: (notice: string | null) => void
  reload: () => void
}

/** Saving where cards are: by hand, or by a Tidy, which can be undone once. */
function useTidying(parts: TidyingParts) {
  const { shownFolder, openCanvas, records, requests, settings, setError, setNotice, reload } = parts
  const { canvas, setCanvas, fetched, savedPositions } = records

  const savePositions = (positions: Record<string, Point>) => {
    // D226: Shown at once; saved in the background. Positions are layout, not history. The answer is
    // what went wrong with the save, if anything, for the one who waits for it.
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

  // D199, D207: The last Tidy's earlier positions, for its one-step Undo tidy, while its canvas is the one
  // open. Positions are not in the history, so History cannot put them back. With them, the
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
    return Promise.all(Object.entries(sides).map(([id, turned]) => api.updateTransition(id, turned))).then(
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
  const tidy = (before: Positions, after: Positions, sides?: TidySides) => {
    const waiting = requests.takeWaiting()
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
  const undoTidy = () => {
    if (!tidyUndo) return Promise.resolve()
    // Records deleted since the tidy are left out.
    const known = new Set([...canvas.nodes, ...canvas.groups, ...subsOf(canvas)].map((r) => r.id))
    const edges = new Set(canvas.transitions.map((t) => t.id))
    const saved = saveLayout(
      Object.fromEntries(Object.entries(tidyUndo.before).filter(([id]) => known.has(id))),
      Object.fromEntries(Object.entries(tidyUndo.sides).filter(([id]) => edges.has(id))),
    )
    setTidied(null)
    return saved
  }
  // D207, D209: The springs layout (ELK), loaded when first used, with the arrow room from the settings.
  const arrowRoom = settings?.tidy_arrow_room
  const springLayout = useCallback(
    async (boxes: TidyBox[], links: TidyLink[], inPlace: boolean) =>
      (await import('./elkTidy')).springTidy(boxes, links, inPlace, arrowRoom),
    [arrowRoom],
  )
  // Moving a card by hand ends what Undo tidy would put back.
  const dragged = (positions: Record<string, Point>) => {
    setTidied(null)
    savePositions(positions)
  }
  /** For a switch of investigation. */
  const reset = () => setTidied(null)
  return { tidyUndo, tidy, undoTidy, springLayout, dragged, reset }
}

// ---------------------------------------------------------------------------------------------
// Opening, closing and switching

type SwitchingParts = {
  shownInvestigation: ReturnType<typeof useShownInvestigation>
  records: ReturnType<typeof useCanvasRecords>
  viewFetched: RefObject<number>
  remembered: ReturnType<typeof useRememberedView>
  energy: ReturnType<typeof useEnergyChoices>
  views: ReturnType<typeof useViewChoices>
  drawer: ReturnType<typeof useDrawer>
  selection: ReturnType<typeof useSelection>
  placing: ReturnType<typeof usePathwayPlacing>
  history: ReturnType<typeof useHistory>
  tidying: ReturnType<typeof useTidying>
  dialogs: ReturnType<typeof useDialogs>
  messages: ReturnType<typeof useMessages>
  sync: ReturnType<typeof useSync>
  settings: ReturnType<typeof useSettings>
}

/** Shows another investigation, or the start page, with everything about the last one forgotten. */
function investigationSwitching(parts: SwitchingParts) {
  const { shownInvestigation, records, viewFetched, remembered, energy, views, drawer } = parts
  const { selection, placing, history, tidying, dialogs, messages, sync, settings } = parts
  const { identity, identityVersion, setInvestigation, setShown } = shownInvestigation
  const { setError, setNotice } = messages

  /** fresh: the investigation was closed in between (to resolve a sync conflict), so it is
   * shown anew even if it is the one this render still has. */
  const resetInvestigation = (inv: Investigation | null) => {
    const leaving = !!identity.current
    identity.current = inv?.folder ?? null
    identityVersion.current += 1
    setInvestigationIdentity(identity.current)
    records.reset()
    viewFetched.current += 1
    remembered.forget()
    energy.reset()
    views.reset()
    drawer.reset()
    dialogs.closeAll(leaving, inv !== null)
    placing.setPlacing(null)
    selection.reset()
    tidying.reset()
    history.reset()
    setInvestigation(inv)
    setShown((n) => n + 1)
    api.settings().then(settings.setSettings, () => undefined)
  }

  const closed = () => {
    resetInvestigation(null)
    sync.setSync(null)
    setError(null)
    setNotice(null)
  }

  const opened = (inv: Investigation, fresh = false) => {
    if (inv.sync) sync.setSync(inv.sync)
    else if (!inv.linked) sync.setSync(null)
    // FR-SYNC-04: Opened, but the pull did not get through: say why.
    const syncProblem =
      inv.sync && (SYNC_PROBLEMS.includes(inv.sync.state) || inv.sync.size_warning) ? syncMessage(inv.sync) : null
    // Opening the investigation already shown keeps the canvas and selection: resetting them when
    // the answer arrives would drop whatever was clicked in the meantime.
    if (!fresh && identity.current === inv.folder) {
      setError(null)
      setNotice(syncProblem)
      views.setView('canvas')
      return
    }
    resetInvestigation(inv)
    setError(null)
    setNotice(syncProblem)
  }

  /** D91: The live link follows a switch made on the server, so it can show the investigation a
   * request opened before that request answers, which moves `identityVersion` on. The answer
   * still stands when its investigation is the one shown (it carries what only it knows, such as
   * the pull's sync state), and not when another one was opened meanwhile. */
  const answerStands = (version: number, inv: Investigation) =>
    version === identityVersion.current || identity.current === inv.folder

  return { closed, opened, answerStands }
}

type Switching = ReturnType<typeof investigationSwitching>

/** On start, shows the investigation the backend has open, if any. */
function useInvestigationAtStart(
  identity: RefObject<string | null | undefined>,
  { opened, closed }: Switching,
  setError: (error: string) => void,
) {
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
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on start, once
  }, [])
}

type LiveParts = {
  shownInvestigation: ReturnType<typeof useShownInvestigation>
  switching: Switching
  reload: () => void
  setSettings: (settings: Settings) => void
  restartDrawer: () => void
}

/** D91: The live link: changes Claude (or another tab) makes show at once; Claude's deletes wait for
 * an answer, and what Claude asks this page to do arrives as commands. */
function useLiveUpdates({ shownInvestigation, switching, reload, setSettings, restartDrawer }: LiveParts) {
  const { investigation, identity, identityVersion } = shownInvestigation
  const folderShown = investigation === undefined ? undefined : investigation?.folder ?? null
  return useLive(folderShown, async (folder) => {
    // Shut down closes the investigation before it pushes and stops: stay in its dialog until
    // then, so the tab does not show the start page with its own Shut down button meanwhile.
    if (isShuttingDown()) return
    if (identity.current !== folder) {
      // Do not load records until their identity and remembered view have been reset together.
      const version = identityVersion.current
      const inv = await api.currentInvestigation()
      if (version !== identityVersion.current) return
      if (inv) switching.opened(inv)
      else switching.closed()
    } else {
      reload()
      // D159: The investigation's thermochemistry is in the settings, so they are read again too.
      api.settings().then(setSettings, () => undefined)
    }
  }, () => {
    // D227: Claude made or changed a saved energy profile. The drawer reads them when it starts, so
    // it starts anew: the profile open in it stays open, as it is saved now.
    restartDrawer()
  })
}

type OpeningParts = {
  dialogs: ReturnType<typeof useDialogs>
  messages: ReturnType<typeof useMessages>
  identityVersion: RefObject<number>
  switching: Switching
}

/** Opening a folder or cloning into one, and the dialogs that answer a refusal. */
function openingActions({ dialogs, messages, identityVersion, switching }: OpeningParts) {
  const { show, hide } = dialogs
  const { setError, setNotice } = messages
  const openFailed = (folder: string, again?: LockPrompt['again']) => (err: unknown) => {
    if (err instanceof ApiError && err.lock) {
      show('lockPrompt', { folder, host: err.lock.host, openedAt: err.lock.opened_at, canForce: err.lock.can_force, again })
    } else if (err instanceof ApiError && err.syncConflict) {
      show('conflict', err.syncConflict)
    } else if (err instanceof ApiError && err.needsUpgrade) {
      show('upgrade', { folder, again })
    } else {
      setError(errorText(err))
    }
  }

  const openFolder = (folder: string, force = false, upgradeConfirmed = false) => {
    hide('picker')
    hide('lockPrompt')
    hide('upgrade')
    const version = identityVersion.current
    api.openInvestigation(folder, force, upgradeConfirmed).then(
      (inv) => switching.answerStands(version, inv) && switching.opened(inv),
      openFailed(folder),
    )
  }

  const cloneInto = (url: string, folder: string) => {
    hide('cloning')
    setNotice(null)
    setError(null)
    const version = identityVersion.current
    api.cloneInvestigation(url, folder).then(
      (inv) => switching.answerStands(version, inv) && switching.opened(inv),
      openFailed(folder),
    )
  }
  return { openFailed, openFolder, cloneInto }
}

/** D235: The start page lists each recent folder's playgrounds; they are read again when it shows and
 * whenever the recent list changes. */
function usePlaygroundRows(investigation: Investigation | null | undefined, recent: Settings['recent'] | undefined) {
  const [playgroundRows, setPlaygroundRows] = useState<Record<string, PlaygroundRow[]>>({})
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
  }, [investigation, recent])
  return { playgroundRows, setPlaygroundRows }
}

/** What the notice says once a playground is merged into its original. */
function mergedNotice(name: string, result: MergeResult): string {
  const { added, changed, removed } = result.counts
  return (
    `Merged ${name}: ${added} added, ${changed} changed, ${removed} removed.` +
    (result.backup ? ` A copy from before is in backups as ${result.backup}.` : '') +
    (result.saga_jobs?.notice ? ` ${result.saga_jobs.notice}` : '')
  )
}

/** What the notice says once a playground's merge is undone. */
function mergeUndoneNotice(result: MergeUndo): string {
  return (
    `Undid the merge of ${result.name}.` +
    (result.playground_back ? ` ${result.name} can be changed and merged again.` : '') +
    ((result.saga_back ?? 0) > 0
      ? ` ${result.saga_back} Saga job${result.saga_back === 1 ? '' : 's'} moved back to ${result.name}.`
      : '') +
    (result.backup ? ` A copy from before is in backups as ${result.backup}.` : '')
  )
}

type PlaygroundParts = OpeningParts & {
  opening: ReturnType<typeof openingActions>
  reload: () => void
  setPlaygroundRows: (rows: Record<string, PlaygroundRow[]>) => void
}

/** Making, merging, detaching and discarding playgrounds. */
function playgroundActions(parts: PlaygroundParts) {
  const { dialogs, messages, identityVersion, switching, opening, reload, setPlaygroundRows } = parts
  const { windows, show, hide } = dialogs
  const { setError, setNotice } = messages
  const { openFailed } = opening

  // D235, D235i, D263a: Make a playground of the investigation in `folder` and open it. A refusal the open dialogs
  // answer (open elsewhere, an upgrade, a sync conflict) closes the New playground dialog and
  // asks there, making the playground again on the answer; any other is the dialog's to show.
  // `name` null takes the next "Playground N"; `alone` turns Work on its own on there; `then`
  // is told the playground once it is open.
  const makePlayground = (
    folder: string,
    name: string | null,
    force = false,
    upgradeConfirmed = false,
    alone?: { job_limit: number; cloud: boolean; saga_jobs?: boolean },
    then?: (made: Investigation) => void,
  ): Promise<void> => {
    hide('lockPrompt')
    hide('upgrade')
    const version = identityVersion.current
    return api.createPlayground(folder, name, force, upgradeConfirmed, alone).then(
      (inv) => {
        hide('playgroundFor')
        if (!switching.answerStands(version, inv)) return
        // Shown anew, unless the live link showed it already.
        switching.opened(inv, version === identityVersion.current)
        if (inv.notice) setNotice(inv.notice)
        then?.(inv)
      },
      (err: unknown) => {
        if (err instanceof ApiError && (err.lock || err.needsUpgrade || err.syncConflict)) {
          hide('playgroundFor')
          openFailed(folder, (force, upgrade) =>
            void makePlayground(folder, name, force, upgrade, alone, then).catch(openFailed(folder)),
          )(err)
          return
        }
        throw err
      },
    )
  }

  // D235h: Merge… closes what is open, opens the playground's original (as Open does: pulled first,
  // the lock and upgrade prompts asking again) and shows the review over it.
  const startMerge = (folder: string, force = false, upgradeConfirmed = false) => {
    hide('lockPrompt')
    hide('upgrade')
    setError(null)
    const version = identityVersion.current
    api.startMerge(folder, force, upgradeConfirmed).then(
      (inv) => {
        // The live link may have shown the original already (it follows the switch); the
        // review is shown either way.
        if (switching.answerStands(version, inv)) switching.opened(inv, version === identityVersion.current)
        show('merging', { folder, review: inv.review })
      },
      (err: unknown) => openFailed(folder, (force, upgrade) => startMerge(folder, force, upgrade))(err),
    )
  }

  const merged = (result: MergeResult) => {
    const name = windows.merging?.review.playground.name ?? 'the playground'
    hide('merging')
    setNotice(mergedNotice(name, result))
  }

  // D235j: A playground's merge undone from its history entry.
  const mergeUndone = (result: MergeUndo) => {
    hide('undoing')
    reload()
    setNotice(mergeUndoneNotice(result))
  }

  // D235g: A playground discarded (from its band, closing it, or from the start page).
  const discarded = (fromBand: boolean) => {
    hide('discarding')
    if (fromBand) switching.closed()
    else api.playgrounds().then(setPlaygroundRows, () => undefined)
  }

  // D236: A playground made its own investigation, which is now open (from its band or its row). The
  // dialog stays over the page until the answer arrives, so nothing else was opened meanwhile.
  const detached = (inv: Investigation & { notice: string | null }) => {
    hide('detaching')
    switching.opened(inv, true)
    if (inv.notice) setNotice(inv.notice)
  }
  return { makePlayground, startMerge, merged, mergeUndone, discarded, detached }
}

type SyncParts = {
  shownInvestigation: ReturnType<typeof useShownInvestigation>
  sync: ReturnType<typeof useSync>
  dialogs: ReturnType<typeof useDialogs>
  messages: ReturnType<typeof useMessages>
  switching: Switching
  openFailed: ReturnType<typeof openingActions>['openFailed']
}

/** Syncing with GitHub, resolving a conflict, and closing (which pushes). */
function syncActions({ shownInvestigation, sync, dialogs, messages, switching, openFailed }: SyncParts) {
  const { investigation, identity, identityVersion } = shownInvestigation
  const { setSync, setSyncing } = sync
  const { windows, show, hide } = dialogs
  const { setError, setNotice } = messages

  const syncNow = () => {
    if (!investigation) return
    setSyncing(true)
    api.syncNow().then(
      (status) => {
        setSyncing(false)
        setSync(status)
        if (status.state === 'diverged') show('conflict', { ...status, folder: investigation.folder })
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
    if (!windows.conflict) return
    const folder = windows.conflict.folder
    // The backend closes the investigation to resolve; it is opened again afterwards.
    if (investigation && investigation.folder === folder) switching.closed()
    api.resolveSync(folder, keep).then(
      () => {
        hide('conflict')
        api.openInvestigation(folder).then((inv) => switching.opened(inv, true), openFailed(folder))
      },
      (err: unknown) => {
        hide('conflict')
        setError(errorText(err))
      },
    )
  }

  const close = () => {
    const folder = investigation?.folder
    const version = identityVersion.current
    api.closeInvestigation().then((status) => {
      if (version !== identityVersion.current && identity.current !== null) return
      if (version === identityVersion.current) switching.closed()
      // FR-SYNC-05: Closing pushes a linked investigation.
      if (status && folder && status.state === 'diverged') show('conflict', { ...status, folder })
      else if (status && SYNC_PROBLEMS.includes(status.state)) setError(syncMessage(status))
    }, (err: unknown) => setError(errorText(err)))
  }
  return { syncNow, keepCopy, close }
}

/** FR-INV-02: Creating a new investigation from the folder dialog, which stays open meanwhile and says why
 * one could not be created. */
function useFolderCreation({ dialogs, messages, identityVersion, switching }: OpeningParts) {
  const { show, hide } = dialogs
  const { setError } = messages
  const [creating, setCreating] = useState(false)
  const [createProblem, setCreateProblem] = useState<{ message: string; existing: string | null } | null>(null)
  // Tells an answer to a dialog since closed or changed.
  const createAttempt = useRef(0)
  // Set by the start page's "Build mechanism from folder…", which makes a new investigation first.
  const buildAfterCreate = useRef<BuildKind | null>(null)

  /** Closing the folder dialog, or moving on in it: forget the last try to create. */
  const clearCreate = () => {
    createAttempt.current += 1
    setCreating(false)
    setCreateProblem(null)
  }
  const closePicker = () => {
    clearCreate()
    buildAfterCreate.current = null
    hide('picker')
  }
  const createThenBuild = (kind: BuildKind) => {
    buildAfterCreate.current = kind
    show('picker', 'create')
  }

  const createAt = (folder: string, name: string) => {
    const version = identityVersion.current
    const attempt = ++createAttempt.current
    setCreating(true)
    setCreateProblem(null)
    api.createInvestigation(folder, name).then(
      (inv) => {
        const build = attempt === createAttempt.current ? buildAfterCreate.current : null
        if (attempt === createAttempt.current) closePicker()
        // D263a: the live update may open the new investigation before this answer arrives; its
        // build dialog is still wanted then.
        if (!switching.answerStands(version, inv)) return
        switching.opened(inv)
        if (build) show('building', build)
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
  return { creating, createProblem, clearCreate, closePicker, createThenBuild, createAt }
}

/** D263a: "Build mechanism from folder…": the build the Claude panel of the investigation in `folder`
 * is to start. */
function useBuildStart(
  investigation: Investigation | null | undefined,
  hide: ReturnType<typeof useDialogs>['hide'],
  setSideTab: (tab: SideTab) => void,
  makePlayground: ReturnType<typeof playgroundActions>['makePlayground'],
) {
  const [buildRun, setBuildRun] = useState<(BuildRun & { folder: string }) | null>(null)
  // D263a, FR-PANEL-09: The start dialog accepted. An investigation gets a playground first, opened with Work on its
  // own on at the build's limit; then (or at once in a playground) the Claude panel is shown and
  // starts the build.
  const startBuild = async (run: BuildRun) => {
    if (!investigation) return
    const start = (folder: string) => {
      setBuildRun({ ...run, folder })
      setSideTab('claude')
    }
    if (investigation.playground) {
      hide('building')
      start(investigation.folder)
      return
    }
    await makePlayground(investigation.folder, null, false, false, { job_limit: run.jobLimit, cloud: run.cloud }, (made) =>
      start(made.folder),
    )
    hide('building')
  }
  return { buildRun, setBuildRun, startBuild }
}

type SharingParts = {
  dialogs: ReturnType<typeof useDialogs>
  messages: ReturnType<typeof useMessages>
  identity: RefObject<string | null | undefined>
  views: ReturnType<typeof useViewChoices>
  energy: ReturnType<typeof useEnergyChoices>
  drawer: ReturnType<typeof useDrawer>
  openCanvas: string | null
}

/** The read-only copy: its dialog's error and choice, and saving it. */
function useSharing({ dialogs, messages, identity, views, energy, drawer, openCanvas }: SharingParts) {
  const { show, hide } = dialogs
  const { setError, setNotice } = messages
  const [shareError, setShareError] = useState<string | null>(null)
  // D310, A225: Whether the copy says where its files came from; ticked each time the dialog opens, never
  // remembered.
  const [shareOrigins, setShareOrigins] = useState(true)
  const saveSnapshot = () => {
    show('sharing', 'saving')
    setShareError(null)
    // The dialog closes when another investigation is opened meanwhile, and stays closed.
    const folder = identity.current
    const stillShown = () => identity.current === folder
    // D128: The copy opens on what is shown here.
    const view = {
      mode: views.mode,
      level: energy.energyLevel,
      energy_type: energy.energyType,
      edge_energies: energy.edgeEnergies,
      filters: views.filters,
      expanded: [...views.expanded],
      canvas: openCanvas,
      drawer: { open: drawer.drawerOpen, tab: drawer.drawerView?.tab ?? 'profile' },
    }
    api.exportSnapshot(drawer.drawerPaths, energy.referenceId, view, drawer.drawerReference, shareOrigins).then(
      ({ blob, name }) => {
        downloadBlob(blob, name)
        if (stillShown()) hide('sharing')
        setNotice(`Saved “${name}”. It opens in a browser, offline, and cannot be edited.`)
      },
      (err: unknown) => {
        if (!stillShown()) {
          setError(`The read-only copy was not saved: ${errorText(err)}`)
          return
        }
        show('sharing', 'ask')
        setShareError(errorText(err))
      },
    )
  }
  return { shareError, setShareError, shareOrigins, setShareOrigins, saveSnapshot }
}

// ---------------------------------------------------------------------------------------------
// Imports that finish on their own

/** D238: The notice for a TS guess, which comes in as a new TS node between its two ends. */
function tsGuessNotice(job: LocalJob): string {
  return (
    `The TS guess between “${job.ts_guess?.start_label ?? job.node_label}” and “${job.ts_guess?.end_label ?? ''}” is done and imported as a new TS node between them${job.imported?.corrected_node_id ? ', with its PBE-corrected guess below it' : ''} (it can be undone in History).` +
    (tsCheckText(job) ? ` ${tsCheckText(job)}` : '')
  )
}

/** D240: The notice for a single point, which comes in as a calculation on its node. */
function singlePointNotice(job: LocalJob): string {
  const where = job.imported?.derived ? 'a node derived from' : ''
  const energy = job.result?.energy
  return `The ${job.level} single point of “${job.node_label}” is done and added to ${where ? `${where} ` : ''}it${energy != null ? ` (E ${energy.toFixed(6)} Eh)` : ''} (it can be undone in History).`
}

/** D218: The notice for a scan, which comes in as a node of its own. */
function scanNotice(job: LocalJob): string {
  return (
    `The ${job.level} ${job.scan?.grid ? 'grid scan' : 'scan'} of “${job.node_label}” is done and imported as a node of its own beside it (it can be undone in History).` +
    (scanText(job) ? ` ${scanText(job)}` : '')
  )
}

/** The notice for a refine or TS search, which comes in onto its node. */
function refineNotice(job: LocalJob): string {
  const where = job.imported?.derived ? 'a node derived from' : ''
  return (
    `The ${job.level} ${job.transition ? 'TS search' : 'refine'} of “${job.node_label}” is done and imported onto ${where ? `${where} ` : ''}it${job.imported?.replaced ? `, replacing its ${job.level} geometry` : ''} (it can be undone in History).` +
    (tsCheckText(job) ? ` ${tsCheckText(job)}` : '')
  )
}

/** What the notice says when a job run on this computer is done. */
function localImportNotice(job: LocalJob): string {
  if (job.awaiting_choice && !job.imported) {
    // D260: Its result would replace the node's geometry at its level: the user picks.
    return `The ${job.level} refine of “${job.node_label}” is done. Its result can replace the node’s ${job.replace_offer?.level_label ?? ''} geometry or go to a derived node: choose in Local jobs.`
  }
  if (job.kind === 'ts_guess') return tsGuessNotice(job)
  if (job.kind === 'single_point') return singlePointNotice(job)
  if (job.scan) return scanNotice(job)
  return refineNotice(job)
}

type ImportParts = {
  investigation: Investigation | null | undefined
  dialogs: ReturnType<typeof useDialogs>
  setNotice: (notice: string) => void
  setView: (view: View) => void
  reload: () => void
}

/** What comes back from cloud sessions and from jobs on this computer, and is imported by itself. */
function useBackgroundImports({ investigation, dialogs, setNotice, setView, reload }: ImportParts) {
  const { show } = dialogs
  // D115: A scan path that came back from its cloud session becomes a node.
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

  /** D318, FR-IMP-10: A conformer search's crest_conformers.xyz in the CREST import preview. */
  const openEnsemble = (text: string, label: string, method: string, charge: number, multiplicity: number) => {
    const file = new File([text], `${label || 'node'} CREST.xyz`, { type: 'chemical/x-xyz' })
    setView('canvas')
    show('importRequest', { targetId: null, files: [file], position: null, ensemble: { method, charge, multiplicity } })
  }

  // D213: A refine run on this computer is imported onto its node when it is done.
  const localImported = (job: LocalJob) => {
    reload()
    setNotice(localImportNotice(job))
  }
  const localJobs = useLocalJobs(investigation?.folder ?? null, localImported, (job, message) =>
    setNotice(
      `The ${job.level} ${job.kind === 'single_point' ? 'single point' : 'refine'} of “${job.node_label}” could not be imported: ${message} (Local jobs)`,
    ),
  )
  const runningLocal = localJobs.jobs.filter((job) => job.active).length
  return { pathImported, openEnsemble, localImported, localJobs, runningLocal }
}

// ---------------------------------------------------------------------------------------------
// Selection and focus

/** The ids of what is selected, sorted by what they are. */
function selectedIds(selection: InspectorSelection, multi: string[], groupIds: Set<string>) {
  if (multi.length >= 2) {
    return {
      nodes: multi.filter((id) => !groupIds.has(id)),
      groups: multi.filter((id) => groupIds.has(id)),
      transitions: [],
      branch_id: null,
    }
  }
  return {
    nodes: selection?.kind === 'node' ? [selection.id] : [],
    groups: selection?.kind === 'group' ? [selection.id] : [],
    transitions: selection?.kind === 'edge' ? [selection.id] : [],
    branch_id: selection?.kind === 'branch' ? selection.id : null,
  }
}

type ReportParts = {
  investigation: Investigation | null | undefined
  canvas: Canvas
  selection: ReturnType<typeof useSelection>
  view: View
  shownEnergy: ReturnType<typeof shownEnergies>
  referenceId: string | null
}

/** D91: Tells the backend what this tab shows, for Claude's get_selection ("this node"). The tab used
 * last wins. */
function useSelectionReport({ investigation, canvas, selection: chosen, view, shownEnergy, referenceId }: ReportParts) {
  const { selection, multi } = chosen
  const { levelKey, shownType } = shownEnergy
  const groupIds = useMemo(() => new Set(canvas.groups.map((g) => g.id)), [canvas.groups])
  useEffect(() => {
    if (!investigation) return
    const report = {
      ...selectedIds(selection, multi, groupIds),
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
}

type NavigationParts = {
  records: ReturnType<typeof useCanvasRecords>
  views: ReturnType<typeof useViewChoices>
  selection: ReturnType<typeof useSelection>
  openCanvas: string | null
  setNotice: (notice: string | null) => void
  reload: () => void
}

/** Going to a record: selecting it, opening the canvas that draws it and centring on it. */
function recordNavigation({ records, views, selection: chosen, openCanvas, setNotice, reload }: NavigationParts) {
  const { canvas } = records
  const { expanded, setCanvasId, setView } = views
  const { selection, setMulti, choose, focusOn } = chosen
  const subs = subsOf(canvas)

  // Showing a record means opening its canvas unless the open one already draws it (on itself
  // or in a box expanded here).
  const reveal = (id: string) => {
    const on = canvasOf(canvas, id)
    if (on !== undefined && !visibleCanvases(subs, openCanvas, expanded).has(on)) setCanvasId(on)
  }
  // A stub at the rim of an open box: open the canvas its record is on, and select it.
  const openRecord = (id: string) => {
    const on = canvasOf(canvas, id)
    if (on === undefined) return
    setCanvasId(on)
    let kind: 'group' | 'sub' | 'node' = 'node'
    if (canvas.groups.some((g) => g.id === id)) kind = 'group'
    else if (subs.some((b) => b.id === id)) kind = 'sub'
    choose({ kind, id })
    focusOn(id)
  }
  const selectNode = (id: string, centre = false) => {
    setNotice(null)
    choose({ kind: 'node', id })
    setView('canvas')
    // D69: A free species is not on the canvas, so there is nothing to centre.
    const onCanvas = canvas.nodes.find((n) => n.id === id)
    if (onCanvas) reveal(onCanvas.group_id ?? id)
    if (centre && onCanvas) focusOn(onCanvas.group_id ?? id)
  }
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
    // D193: The canvas that draws it with both ends.
    const on = transitionCanvas(canvas, id)
    if (canvas.transitions.some((t) => t.id === id) && !visibleCanvases(subs, openCanvas, expanded).has(on)) setCanvasId(on)
  }
  const goTo = (id: string) => {
    if (canvas.groups.some((g) => g.id === id)) selectGroup(id)
    else if (subs.some((b) => b.id === id)) selectSub(id)
    else selectNode(id, true)
  }
  const cleared = () => {
    choose(null)
    reload()
  }
  // A shift-click: adds the card to the selection, which starts from what is already selected.
  const toggleNode = (id: string) =>
    setMulti((current) => {
      let base = current
      if (!base.length) {
        const card = selection?.kind === 'node' || selection?.kind === 'group' || selection?.kind === 'sub'
        base = card ? [selection.id] : []
      }
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id]
    })
  return {
    reveal, openRecord, selectNode, selectGroup, selectBranch, selectEdge, goTo, cleared, toggleNode,
  }
}

/** The one selected record of each kind, as the inspector shows it. */
function selectedRecords(canvas: Canvas, selection: InspectorSelection) {
  const id = selection?.id
  return {
    selectedNode:
      selection?.kind === 'node'
        ? (canvas.nodes.find((n) => n.id === id) ?? canvas.species.find((n) => n.id === id))
        : undefined,
    selectedGroup: selection?.kind === 'group' ? canvas.groups.find((g) => g.id === id) : undefined,
    selectedEdge: selection?.kind === 'edge' ? canvas.transitions.find((t) => t.id === id) : undefined,
    selectedBranch: selection?.kind === 'branch' ? canvas.branches.find((b) => b.id === id) : undefined,
    selectedSub: selection?.kind === 'sub' ? subsOf(canvas).find((b) => b.id === id) : undefined,
  }
}

/** The multi-selection's records. */
function multiRecords(canvas: Canvas, multi: string[]) {
  const subs = subsOf(canvas)
  return {
    multiNodes: multi.map((id) => canvas.nodes.find((n) => n.id === id)).filter((n): n is Node => !!n),
    multiGroups: multi.map((id) => canvas.groups.find((g) => g.id === id)).filter((g): g is Group => !!g),
    multiSubs: multi.map((id) => subs.find((b) => b.id === id)).filter((b): b is SubInvestigation => !!b),
  }
}

// ---------------------------------------------------------------------------------------------
// Editing: nodes, imports, groups, notes and analyses

type EditingParts = {
  canvas: Canvas
  openCanvas: string | null
  dialogs: ReturnType<typeof useDialogs>
  messages: ReturnType<typeof useMessages>
  selection: ReturnType<typeof useSelection>
  setView: (view: View) => void
  reload: () => void
}

/** Adding nodes and species, the import queue, and a node's menu actions. */
function nodeActions({ canvas, openCanvas, dialogs, messages, selection, setView, reload }: EditingParts) {
  const { show } = dialogs
  const { setError, setNotice } = messages
  const { choose, focusOn } = selection

  const addSpecies = () =>
    api.createNode({ kind: 'species', label: `Species ${canvas.species.length + 1}` }).then(
      (node) => {
        reload()
        choose({ kind: 'node', id: node.id })
        setView('canvas')
      },
      (err: unknown) => setError(errorText(err)),
    )

  const addNode = (position?: Point) => {
    // D193: On the canvas open, right of what it holds.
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
    show('importRequest', (current) => {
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

  const importOnto = (id: string) => show('importRequest', { targetId: id, files: [], position: null })
  // FR-3D-06: As the coordinates' Copy does.
  const copyXyz = (node: Node) => {
    if (!node.xyz) return
    navigator.clipboard.writeText(node.xyz).then(
      () => setNotice(`Copied the xyz of “${nodeOrSpeciesName(node)}” to the clipboard.`),
      () => setError('The browser did not allow copying; use Copy under Coordinates in the node’s panel.'),
    )
  }
  const openSettings = (section?: string) => {
    show('settings', { section })
  }
  return { addSpecies, addNode, nextImport, importOnto, copyXyz, openSettings }
}

/** What the inspector's saves do to the selection. */
function useInspectorSaves(
  selection: ReturnType<typeof useSelection>,
  setNotice: (notice: string | null) => void,
  reload: () => void,
) {
  const { multi, choose } = selection
  const changed = (node: Node, message?: string) => {
    setNotice(message ?? null)
    choose({ kind: 'node', id: node.id })
    reload()
  }
  // The node the inspector shows, read when a save answers, which may be after another click.
  const inspected = useRef<string | null>(null)
  useEffect(() => {
    inspected.current = multi.length < 2 && selection.selection?.kind === 'node' ? selection.selection.id : null
  })
  // D323d: A field saved in the inspector selects nothing; a node derived by it is selected only while
  // the edited one still is.
  const savedInInspector = (edited: string, node: Node, message?: string) => {
    setNotice(message ?? null)
    if (node.id !== edited && inspected.current === edited) choose({ kind: 'node', id: node.id })
    reload()
  }
  return { changed, savedInInspector }
}

type CanvasEditParts = {
  setCanvas: ReturnType<typeof useCanvasRecords>['setCanvas']
  show: Show
  setError: (error: string) => void
  fetchRecords: () => void
}

/** Edits made on the canvas's groups and notes; shown at once and saved in the background. */
function useGroupAndNoteEdits({ setCanvas, show, setError, fetchRecords }: CanvasEditParts) {
  const setGroupLayout = useCallback((id: string, layout: GroupLayout) => {
    // A21: Shown at once; saved in the background, like positions.
    setCanvas((current) => ({ ...current, groups: current.groups.map((g) => (g.id === id ? { ...g, layout } : g)) }))
    api.updateGroup(id, { layout }).catch((err: unknown) => setError(errorText(err)))
  }, [setCanvas, setError])

  const orderGroup = useCallback((id: string) => show('ordering', id), [show])

  const openNote = useCallback((noteId: string) => show('noteEditing', { noteId }), [show])
  // Nothing else on the canvas changes with it.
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
    [fetchRecords, setCanvas, setError],
  )
  return { setGroupLayout, orderGroup, openNote, layoutNote }
}

/** D210: Every group drawn on the open canvas (in it, or in a sub-investigation expanded on it),
 * expanded or collapsed at once, from the toolbar (it expands them while any is collapsed) or the
 * palette. */
function shownGroupsOf(canvas: Canvas, openCanvas: string | null, views: ReturnType<typeof useViewChoices>) {
  const { expanded, setExpanded } = views
  const drawn = visibleCanvases(subsOf(canvas), openCanvas, expanded)
  const shownGroups = canvas.groups.filter((g) => drawn.has(g.canvas_id ?? null))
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
  return { shownGroups, groupsToOpen, setGroupsOpen, groupsItems }
}

/** The first of "name", "name (2)", "name (3)"… not yet taken. */
function unusedName(name: string, taken: Set<string>): string {
  let unused = name
  for (let n = 2; taken.has(unused); n++) unused = `${name} (${n})`
  return unused
}

/** The first "Kind N" not yet taken, counting from one past how many there are. */
function nextNumberedName(kind: string, existing: { name: string }[]): string {
  const taken = new Set(existing.map((item) => item.name))
  let n = existing.length + 1
  while (taken.has(`${kind} ${n}`)) n++
  return `${kind} ${n}`
}

type AnalysisParts = {
  levelKey: string | null
  referenceId: string | null
  views: ReturnType<typeof useViewChoices>
  setError: (error: string) => void
  reload: () => void
}

/** Making a selectivity, equilibrium or turnover from what is selected, and showing it. */
function analysisActions({ levelKey, referenceId, views, setError, reload }: AnalysisParts) {
  const showCreated = (created: { id: string }) => {
    views.setOpenAnalysis(created.id)
    views.setView('analyses')
    reload()
  }
  const failed = (err: unknown) => setError(errorText(err))

  // D83: One outcome per selected TS or group, named after it; the user renames them later.
  const newSelectivity = (nodes: Node[], groups: Group[]) => {
    const used = new Set<string>()
    const outcomes = [...groups, ...nodes].map((item) => {
      const name = unusedName(('kind' in item ? nodeName(item) : item.label || 'Group').trim(), used)
      used.add(name)
      return { name, members: [item.id], experimental: null }
    })
    api
      .selectivities()
      .then((existing) =>
        api.createSelectivity({
          name: nextNumberedName('Selectivity', existing),
          level: levelKey,
          // D103: Balanced from the energy view's reference, as the node cards are.
          reference_id: referenceId,
          outcomes,
        }),
      )
      .then(showCreated, failed)
  }

  // D171: A conformer equilibrium of the selected conformers, TSs and groups.
  const newEquilibrium = (nodes: Node[], groups: Group[]) => {
    const members = [...groups.map((g) => g.id), ...nodes.map((n) => n.id)].map((id) => ({ id, count: 1 }))
    api
      .equilibria()
      .then((existing) =>
        api.createEquilibrium({ name: nextNumberedName('Conformer equilibrium', existing), level: levelKey, members }),
      )
      .then(showCreated, failed)
  }

  // D86: A turnover of a closed pathway from the drawer, named after the pathway.
  const newTurnover = (path: string[], name: string) => {
    api
      .turnovers()
      .then((existing) => {
        const taken = new Set(existing.map((t) => t.name))
        return api.createTurnover({ name: unusedName(name, taken), path, level: levelKey })
      })
      .then(showCreated, failed)
  }
  return { newSelectivity, newEquilibrium, newTurnover }
}

// ---------------------------------------------------------------------------------------------
// The state of the whole page

/** Everything the page holds, by subject, wired together. The order of the hooks that have
 * effects matters: each effect runs after those of the hooks above it. */
function useAppPage() {
  const messages = useMessages()
  const { setError, setNotice } = messages
  const settings = useSettings(setError)
  const dialogs = useDialogs()
  const { windows, show, hide } = dialogs
  const shownInvestigation = useShownInvestigation()
  const { investigation, identity, identityVersion, shown } = shownInvestigation
  const sync = useSync()

  // What is looked at.
  const views = useViewChoices()
  const records = useCanvasRecords()
  const { canvas } = records
  const selection = useSelection(show, setNotice)
  const energy = useEnergyChoices()
  const shownEnergy = shownEnergies(energy)
  const drawer = useDrawer()
  const panels = usePanels()
  const remote = useRemote()
  const placeTarget = placeTargetOf(windows, selection.selection, canvas)
  const placing = usePathwayPlacing(placeTarget, drawer.drawerView?.profile_id ?? null, canvas)
  const remembered = useRememberedView({ shownInvestigation, views, energy, drawer })

  // Loading. The canvas and the drawer are drawn once the saved view and the canvas are both in.
  const workReady = remembered.viewRestored === shown && records.canvasIn
  const loader = useEnergyViewLoader(identityVersion, energy.setEnergyView, setError)
  const { setEnergyOptions } = energy
  const fetching = useRecordFetching({ shownInvestigation, records, loadView: loader.loadView, setEnergyOptions, setError })
  const { fetchRecords, reload } = fetching
  const history = useHistory(shownInvestigation, views.view, canvas, setError)

  // The open canvas, while its box exists.
  const subs = subsOf(canvas)
  const openCanvas = views.canvasId !== null && subs.some((s) => s.id === views.canvasId) ? views.canvasId : null
  const requests = useCanvasRequests(selection.ask, setError)
  const tidying = useTidying({
    shownFolder: remembered.shownFolder, openCanvas, records, requests, settings: settings.settings, setError, setNotice, reload,
  })

  // Opening, closing and what comes in from outside.
  const switching = investigationSwitching({
    shownInvestigation, records, viewFetched: loader.viewFetched, remembered, energy, views, drawer, selection, placing,
    history, tidying, dialogs, messages, sync, settings,
  })
  useInvestigationAtStart(identity, switching, setError)
  const claude = useLiveUpdates({
    shownInvestigation, switching, reload, setSettings: settings.setSettings, restartDrawer: drawer.restartBuilding,
  })
  const imports = useBackgroundImports({ investigation, dialogs, setNotice, setView: views.setView, reload })
  useFetchOnChange(loader, shownEnergy, energy.referenceId, fetchRecords)
  useSelectionReport({
    investigation, canvas, selection, view: views.view, shownEnergy, referenceId: energy.referenceId,
  })
  // Stable between renders, so the canvas only rebuilds its nodes when energies change.
  const { shownView, shownType } = shownEnergy
  const { edgeEnergies, referenceId } = energy
  const canvasEnergy: CanvasEnergy = useMemo(
    () => ({ view: shownView, type: shownType, showEdges: edgeEnergies, referenceId, settings: settings.settings }),
    [shownView, shownType, edgeEnergies, referenceId, settings.settings],
  )

  const playgrounds = usePlaygroundRows(investigation, settings.settings?.recent)
  const openingParts = { dialogs, messages, identityVersion, switching }
  const opening = openingActions(openingParts)
  const playground = playgroundActions({
    ...openingParts, opening, reload, setPlaygroundRows: playgrounds.setPlaygroundRows,
  })
  const syncing = syncActions({ shownInvestigation, sync, dialogs, messages, switching, openFailed: opening.openFailed })
  const creation = useFolderCreation(openingParts)
  const build = useBuildStart(investigation, hide, panels.setSideTab, playground.makePlayground)
  const sharing = useSharing({ dialogs, messages, identity, views, energy, drawer, openCanvas })

  // Editing.
  const edits = useGroupAndNoteEdits({ setCanvas: records.setCanvas, show, setError, fetchRecords })
  const groups = shownGroupsOf(canvas, openCanvas, views)
  const labels = useMemo(
    () => new Map([...canvas.nodes, ...canvas.species].map((n) => [n.id, n.label])),
    [canvas.nodes, canvas.species],
  )
  const names = useMemo(() => recordNames(canvas), [canvas])
  const inspectorSaves = useInspectorSaves(selection, setNotice, reload)
  const navigation = recordNavigation({ records, views, selection, openCanvas, setNotice, reload })
  const nodes = nodeActions({ canvas, openCanvas, dialogs, messages, selection, setView: views.setView, reload })
  const analyses = analysisActions({
    levelKey: shownEnergy.levelKey, referenceId, views, setError, reload,
  })

  return {
    messages, settings, dialogs, shownInvestigation, investigation, sync, views, records, canvas, subs, openCanvas,
    selection, energy, shownEnergy, canvasEnergy, drawer, panels, remote, placing, workReady, fetching, history,
    requests, tidying, claude, imports, playgrounds, opening, playground, syncing, creation, build, sharing, edits,
    groups, labels, names, inspectorSaves, navigation, nodes, analyses,
  }
}

type Page = ReturnType<typeof useAppPage>

/** The page while an investigation is shown. */
type OpenPage = Page & { investigation: Investigation }

// ---------------------------------------------------------------------------------------------
// D226: Page commands from Claude: each does what the page's own buttons and menus do. The answer goes
// back to Claude; a refusal says why in words it can act on.

/** What a record is called in an answer to Claude; '' for one without a label. */
function recordLabel({ canvas, subs }: Page, id: string): string {
  return (
    canvas.nodes.find((n) => n.id === id)?.label ??
    canvas.groups.find((g) => g.id === id)?.label ??
    subs.find((b) => b.id === id)?.label ??
    ''
  )
}

/** The canvas is not drawn in History and Analyses: go there, and let it measure its cards. */
async function goToCanvas({ views }: Page) {
  if (views.view === 'canvas') return
  views.setView('canvas')
  await new Promise((resolve) => setTimeout(resolve, 500))
}

async function tidyCommand(page: Page, params: Record<string, unknown>) {
  await goToCanvas(page)
  return page.requests.askCanvas(`tidy-all:${String(params.mode ?? 'columns')}`)
}

async function canvasImageCommand(page: Page, params: Record<string, unknown>, commandId: string) {
  await goToCanvas(page)
  const { name, url } = (await page.requests.askCanvas(`image:${String(params.what)}:${String(params.format)}`)) as {
    name: string
    url: string
  }
  return api.savePageFile(commandId, name, await (await fetch(url)).blob())
}

async function profileImageCommand(page: Page, params: Record<string, unknown>, commandId: string) {
  const profile = params.profile_id as string | undefined
  if (profile !== undefined && !(await api.energyProfiles()).some((p) => p.id === profile))
    throw new Error('No saved energy profile has this id')
  await goToCanvas(page)
  if (profile !== undefined && profile !== page.drawer.drawerView?.profile_id) {
    // D190: The drawer starts anew on that profile; the figure waits for its numbers.
    page.drawer.restartOn((current) => ({ tab: current?.tab ?? 'profile', profile_id: profile }))
  }
  const figure = await page.requests.askFigure(String(params.format))
  if ('error' in figure) throw new Error(figure.error)
  return api.savePageFile(commandId, figure.name, figure.blob)
}

async function undoTidyCommand({ tidying }: Page) {
  if (!tidying.tidyUndo)
    throw new Error('There is no Tidy to undo: a card was moved since, another canvas is open, or none was done')
  await tidying.undoTidy()
  return { undone: true }
}

/** Expands or collapses the groups and sub-investigations named, or every group shown. */
function groupsCommand(page: Page, params: Record<string, unknown>): PageResult {
  const { canvas, subs, views, groups } = page
  const open = params.open === true
  const ids = (params.ids as string[] | undefined) ?? []
  const unknown = ids.filter((id) => !canvas.groups.some((g) => g.id === id) && !subs.some((b) => b.id === id))
  if (unknown.length) throw new Error(`No group or sub-investigation has the id ${unknown.join(', ')}`)
  if (!ids.length) {
    groups.setGroupsOpen(open)
    return { [open ? 'expanded' : 'collapsed']: groups.shownGroups.map((g) => g.label || 'Group') }
  }
  views.setExpanded((current) => {
    const next = new Set(current)
    for (const id of ids) {
      if (open) next.add(id)
      else next.delete(id)
    }
    return next
  })
  return { [open ? 'expanded' : 'collapsed']: ids.map((id) => recordLabel(page, id)) }
}

function showEdge({ canvas, subs, views, openCanvas, selection }: Page, id: string): PageResult {
  selection.choose({ kind: 'edge', id })
  const on = transitionCanvas(canvas, id)
  if (!visibleCanvases(subs, openCanvas, views.expanded).has(on)) views.setCanvasId(on)
  return { shown: 'edge', kind: 'edge' }
}

/** Selects the record with this id and centres on it; without an id, fits the whole canvas. */
async function showCommand(page: Page, params: Record<string, unknown>): Promise<PageResult> {
  const { canvas, subs, selection, navigation } = page
  const id = params.id as string | null | undefined
  await goToCanvas(page)
  if (!id) {
    selection.ask('canvas', 'fit-all')
    return { shown: 'the whole canvas' }
  }
  if (canvas.nodes.some((n) => n.id === id) || canvas.species.some((n) => n.id === id)) {
    navigation.selectNode(id, true)
    const name = recordLabel(page, id) || canvas.species.find((n) => n.id === id)?.label || 'node'
    return { shown: name, kind: 'node' }
  }
  const group = canvas.groups.some((g) => g.id === id)
  if (group || subs.some((b) => b.id === id)) {
    selection.choose({ kind: group ? 'group' : 'sub', id })
    navigation.reveal(id)
    selection.focusOn(id)
    return { shown: recordLabel(page, id), kind: group ? 'group' : 'sub-investigation' }
  }
  if (canvas.transitions.some((t) => t.id === id)) return showEdge(page, id)
  const branch = canvas.branches.find((b) => b.id === id)
  if (branch) {
    selection.choose({ kind: 'branch', id })
    return { shown: branch.name, kind: 'branch' }
  }
  throw new Error('No node, group, sub-investigation, edge or branch has this id')
}

/** Opens a sub-investigation's canvas, or the main one. */
function canvasCommand(page: Page, params: Record<string, unknown>): PageResult {
  const id = (params.sub_id as string | null | undefined) ?? null
  if (id !== null && !page.subs.some((b) => b.id === id)) throw new Error('No sub-investigation has this id')
  page.views.setView('canvas')
  page.selection.choose(null)
  page.views.setCanvasId(id)
  return { canvas: id === null ? 'the main canvas' : recordLabel(page, id) || 'Sub-investigation' }
}

/** The level a view command names (else the one shown), refusing a key that has no energies. */
function askedLevel({ energy, shownEnergy }: Page, params: Record<string, unknown>) {
  if (params.level === undefined) return shownEnergy.levelOption
  const level = energy.energyOptions?.levels.find((l) => l.key === params.level) ?? null
  if (!level) {
    const known = (energy.energyOptions?.levels ?? []).map((l) => l.key).join(', ')
    throw new Error(`No level has this key. The levels with energies: ${known || 'none yet'}`)
  }
  return level
}

/** Refuses a type the level lacks and a reference that is no node or group. */
function checkTypeAndReference(
  { canvas }: Page,
  params: Record<string, unknown>,
  level: EnergyOptions['levels'][number] | null,
) {
  const type = params.energy_type as EnergyType | undefined
  if (type !== undefined && !level?.types.includes(type))
    throw new Error(`This level has no ${type}. It has: ${level?.types.join(', ') || 'no energies'}`)
  const reference = params.reference_id as string | undefined
  if (reference !== undefined && !canvas.nodes.some((n) => n.id === reference) && !canvas.groups.some((g) => g.id === reference))
    throw new Error('No node or group has the id given as the reference')
}

/** Sets the card mode and the energy choices a view command names, noting each in `set`. */
function setEnergyFromCommand(
  page: Page,
  params: Record<string, unknown>,
  level: EnergyOptions['levels'][number] | null,
  set: PageResult,
) {
  const { views, energy } = page
  if (params.mode !== undefined) {
    views.chooseMode(params.mode as ViewMode)
    set.mode = params.mode
  }
  if (params.level !== undefined && level) {
    energy.setEnergyLevel(level.key)
    set.level = level.key
  }
  const type = params.energy_type as EnergyType | undefined
  if (type !== undefined) {
    energy.setEnergyType(type)
    set.energy_type = type
  }
  const reference = params.reference_id as string | undefined
  if (reference !== undefined) {
    energy.setReferenceId(reference)
    set.reference = recordLabel(page, reference)
  }
  if (params.edge_energies !== undefined) {
    energy.setEdgeEnergies(params.edge_energies === true)
    set.edge_energies = params.edge_energies === true
  }
}

/** Opens or closes the drawer on the tab or profile a view command names, noting each in `set`. */
function setDrawerFromCommand({ drawer, views }: Page, params: Record<string, unknown>, set: PageResult) {
  const profile = params.profile_id as string | undefined
  const tab = params.drawer_tab as 'profile' | 'table' | undefined
  if (profile !== undefined || tab !== undefined) {
    // D190: The drawer starts anew on that profile or tab, open below the canvas.
    drawer.restartOn((current) => ({
      tab: tab ?? current?.tab ?? 'profile',
      profile_id: profile ?? current?.profile_id ?? null,
    }))
    if (tab !== undefined) set.drawer_tab = tab
    if (profile !== undefined) set.profile_id = profile
  }
  if (params.drawer !== undefined || profile !== undefined || tab !== undefined) {
    const open = params.drawer !== false
    drawer.setDrawerOpen(open)
    if (open) views.setView('canvas')
    set.drawer = open
  }
}

/** Changes how energies and the drawer are shown; everything is checked before anything is set. */
async function viewCommand(page: Page, params: Record<string, unknown>): Promise<PageResult> {
  const set: PageResult = {}
  const level = askedLevel(page, params)
  checkTypeAndReference(page, params, level)
  const profile = params.profile_id as string | undefined
  if (profile !== undefined && !(await api.energyProfiles()).some((p) => p.id === profile))
    throw new Error('No saved energy profile has this id')
  setEnergyFromCommand(page, params, level, set)
  setDrawerFromCommand(page, params, set)
  return { set }
}

async function runPageCommand(
  page: Page,
  action: string,
  params: Record<string, unknown>,
  commandId: string,
): Promise<PageResult> {
  switch (action) {
    case 'tidy':
      return tidyCommand(page, params)
    case 'canvas_image':
      return canvasImageCommand(page, params, commandId)
    case 'profile_image':
      return profileImageCommand(page, params, commandId)
    case 'undo_tidy':
      return undoTidyCommand(page)
    case 'groups':
      return groupsCommand(page, params)
    case 'show':
      return showCommand(page, params)
    case 'canvas':
      return canvasCommand(page, params)
    case 'view':
      return viewCommand(page, params)
    default:
      throw new Error(`This version of the page cannot do '${action}'`)
  }
}

// ---------------------------------------------------------------------------------------------
// What the canvas, the menus, the palette and the keys run

/** The canvas is memoised: what it is handed keeps its identity, so a render of the app for
 * something else (a notice, the inspector's splitter dragged) does not draw every card and arrow
 * again. Each calls the latest handler, with this render's records. */
function useCanvasHandlers(page: Page) {
  const { subs, dialogs, messages, selection, fetching, navigation, nodes, tidying, requests, groups } = page
  const { show } = dialogs
  const { setError, setNotice } = messages
  const { reload } = fetching
  return {
    select: useStable((next: Selection) => {
      setNotice(null)
      selection.choose(next)
    }),
    openRecord: useStable(navigation.openRecord),
    toggleNode: useStable(navigation.toggleNode),
    connect: useStable((source: string, target: string, sides: TransitionSides) =>
      // D193: An arrow to a closed box ends at a node inside it, picked in a dialog.
      subs.some((b) => b.id === source || b.id === target)
        ? show('boxEnd', { source, target, sides })
        : api.createTransition(source, target, sides).then(reload, (err: unknown) => setError(errorText(err))),
    ),
    moveEnds: useStable((ids: string[], sides: TransitionSides) =>
      Promise.all(ids.map((id) => api.updateTransition(id, sides))).then(reload, (err: unknown) =>
        setError(errorText(err)),
      ),
    ),
    addNode: useStable(nodes.addNode),
    importFiles: useCallback(() => show('importRequest', { targetId: null, files: [], position: null }), [show]),
    dropFiles: useCallback(
      (files: File[], targetId: string | null, position: Point) =>
        show('importRequest', { targetId, files, position }),
      [show],
    ),
    dragged: useStable(tidying.dragged),
    tidy: useStable(tidying.tidy),
    error: useStable(requests.canvasError),
    image: useStable(requests.canvasImage),
    figure: useStable(requests.figureMade),
    undoTidy: useStable(tidying.undoTidy),
    setGroupsOpen: useStable(groups.setGroupsOpen),
    // D344: the drawer takes the way, as its own button does.
    buildStep: useStable((side: BuildSide, id: string) => selection.ask('drawer', `build:${side}:${id}`)),
  }
}

/** D184: What the right-click menus (appMenus.tsx) read and run. */
function menuContextOf(page: OpenPage): MenuContext {
  const { investigation, canvas, subs, dialogs, messages, views, selection, energy, tidying, navigation, nodes } = page
  const { drawer, sync, syncing, sharing, edits, fetching, placing } = page
  return {
    investigation, canvas, subs, expanded: views.expanded, referenceId: energy.referenceId, multi: selection.multi,
    ...multiRecords(canvas, selection.multi),
    placing: placing.placing, tidyUndo: tidying.tidyUndo, sync: sync.sync, syncing: sync.syncing,
    show: dialogs.show, ask: selection.ask, reload: fetching.reload, setError: messages.setError,
    setView: views.setView, setDrawerOpen: drawer.setDrawerOpen, setSelection: selection.setSelection,
    setMulti: selection.setMulti, goTo: navigation.goTo, setCanvasId: views.setCanvasId,
    toggleGroup: views.toggleGroup, orderGroup: edits.orderGroup, addNode: nodes.addNode, importOnto: nodes.importOnto,
    copyXyz: nodes.copyXyz, setReferenceId: energy.setReferenceId, undoTidy: tidying.undoTidy, close: syncing.close,
    syncNow: syncing.syncNow, setShareError: sharing.setShareError, setShareOrigins: sharing.setShareOrigins,
  }
}

/** What the command palette (paletteEntries.ts) reads and runs: the menus' context and more. */
function paletteContextOf(page: OpenPage): PaletteContext {
  const { canvas, selection, views, energy, shownEnergy, canvasEnergy, drawer, panels, remote, settings } = page
  const { groups, nodes, dialogs, navigation } = page
  return {
    ...menuContextOf(page),
    ...selectedRecords(canvas, selection.selection),
    view: views.view, mode: views.mode, chooseMode: views.chooseMode, filters: views.filters,
    setFilters: views.setFilters, edgeEnergies: energy.edgeEnergies, setEdgeEnergies: energy.setEdgeEnergies,
    energyOptions: energy.energyOptions, levelOption: shownEnergy.levelOption, levelKey: shownEnergy.levelKey,
    setEnergyLevel: energy.setEnergyLevel, shownType: shownEnergy.shownType, setEnergyType: energy.setEnergyType,
    withBsse: energy.withBsse, setWithBsse: energy.setWithBsse, canvasEnergy, drawerOpen: drawer.drawerOpen,
    drawerPaths: drawer.drawerPaths, sideTab: panels.sideTab, setSideTab: panels.setSideTab, remote: remote.remote,
    settings: settings.settings, setSettings: settings.setSettings, groupsItems: groups.groupsItems,
    addSpecies: nodes.addSpecies, setOpenAnalysis: views.setOpenAnalysis, openScanEditor: dialogs.openScanEditor,
    openSettings: nodes.openSettings, selectNode: navigation.selectNode, selectBranch: navigation.selectBranch,
    choose: selection.choose, focusOn: selection.focusOn,
  }
}

/** D184: Ctrl K (⌘ K) opens or closes the palette, anywhere but in a terminal or Ketcher. */
function togglePalette(event: KeyboardEvent, target: HTMLElement | null, { windows, show, hide }: Page['dialogs']) {
  if (windows.palette) {
    event.preventDefault()
    hide('palette')
    return
  }
  if (target?.closest('.xterm, .ketcher-drawer') || dialogOpen()) return
  event.preventDefault()
  hide('menu')
  show('palette', true)
}

/** The single keys work only while the canvas has the focus, never while typing, and not under a
 * dialog. */
function canvasTakesKeys(target: HTMLElement | null, { dialogs, views }: Page): boolean {
  const { windows } = dialogs
  if (windows.palette || windows.menu || windows.shortcuts || dialogOpen() || views.view !== 'canvas') return false
  if (typingIn(target)) return false
  const onCanvasFocus = !target || target === document.body || target.closest('.canvas') !== null
  return onCanvasFocus && !target?.closest('button, a, [role="menuitem"]')
}

/** The one node selected, unless it is a species, which is not on the canvas. */
function keyNode({ canvas, selection }: Page): Node | null {
  const { selectedNode } = selectedRecords(canvas, selection.selection)
  return selectedNode && selectedNode.kind !== 'species' && selection.multi.length < 2 ? selectedNode : null
}

/** What Delete or Backspace does to the one record selected. */
function deleteKeyAction(page: Page, node: Node | null): (() => void) | null {
  const { canvas, selection } = page
  const { ask, multi } = selection
  const { selectedGroup, selectedSub, selectedEdge } = selectedRecords(canvas, selection.selection)
  if (multi.length >= 2) return null
  if (node) return () => ask(node.id, 'delete')
  if (selectedGroup) return () => ask(selectedGroup.id, 'remove')
  if (selectedSub) return () => ask(selectedSub.id, 'remove')
  if (selectedEdge) return () => ask(selectedEdge.id, 'delete')
  return null
}

/** What a letter does. */
function letterKeyAction(page: Page, node: Node | null, letter: string): (() => void) | null {
  const { canvas, selection, energy, nodes, views, drawer } = page
  const { selectedGroup } = selectedRecords(canvas, selection.selection)
  const record = selection.multi.length < 2 ? (node ?? selectedGroup) : undefined
  if (letter === 'r' && record) return () => energy.setReferenceId(record.id)
  if (letter === 'i' && node) return () => nodes.importOnto(node.id)
  if (letter === 'f') return () => selection.ask('canvas', 'fit')
  if (letter === 'c') return () => views.chooseMode('compact')
  if (letter === 'e') return () => views.chooseMode('energy')
  if (letter === 's') return () => views.chooseMode('structure')
  if (letter === 'p') return () => drawer.setDrawerOpen(!drawer.drawerOpen)
  return null
}

/** What a key without Ctrl, ⌘ or Alt does on the canvas, or null if nothing. */
function singleKeyAction(page: Page, node: Node | null, key: string): (() => void) | null {
  const { subs, openCanvas, selection, views, dialogs } = page
  if (key === '?') return () => dialogs.show('shortcuts', true)
  if (key === ' ' && node?.xyz) return () => selection.ask(node.id, 'open-3d')
  if (key === 'Delete' || key === 'Backspace') return deleteKeyAction(page, node)
  if (key === 'Escape' && openCanvas !== null && !selection.selection && selection.multi.length < 2) {
    // D193: Esc with nothing selected goes up to the canvas the open box is on.
    return () => views.setCanvasId(subs.find((b) => b.id === openCanvas)?.parent_id ?? null)
  }
  if (key.length === 1) return letterKeyAction(page, node, key.toLowerCase())
  return null
}

/** The keyboard shortcuts. */
function handleKey(event: KeyboardEvent, page: Page) {
  const target = event.target instanceof HTMLElement ? event.target : null
  if (isPaletteKey(event)) {
    togglePalette(event, target, page.dialogs)
    return
  }
  if (!canvasTakesKeys(target, page)) return
  const node = keyNode(page)
  const mod = MAC ? event.metaKey : event.ctrlKey
  if (mod && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'c') {
    if (!node?.xyz || window.getSelection()?.toString()) return
    event.preventDefault()
    page.nodes.copyXyz(node)
    return
  }
  if (event.ctrlKey || event.metaKey || event.altKey) return
  const action = singleKeyAction(page, node, event.key)
  if (!action) return
  event.preventDefault()
  action()
}

// ---------------------------------------------------------------------------------------------
// The sections of the page

/** D135: The display settings every 3D view, card and steric map reads, and what opens the scan
 * editor from inside a panel. */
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

/** The dialogs both the start page and an investigation can open. */
function SharedDialogs({ page }: { page: Page }) {
  const { dialogs, investigation, canvas, settings, remote, openCanvas, imports, claude, drawer } = page
  const { creation, sharing, fetching, messages, views, selection, navigation, inspectorSaves, sync } = page
  const { shownInvestigation, opening, syncing, nodes } = page
  return (
    <AppDialogs
      windows={dialogs.windows}
      investigation={investigation}
      canvas={canvas}
      settings={settings.settings}
      remote={remote.remote}
      openCanvas={openCanvas}
      stericColours={settings.stericColours}
      localJobs={imports.localJobs}
      claudeRequests={claude.requests}
      drawerPaths={drawer.drawerPaths}
      creating={creation.creating}
      createProblem={creation.createProblem}
      shareError={sharing.shareError}
      shareOrigins={sharing.shareOrigins}
      show={dialogs.show}
      hide={dialogs.hide}
      inspect={dialogs.inspect}
      openScanEditor={dialogs.openScanEditor}
      reload={fetching.reload}
      fetchRecords={fetching.fetchRecords}
      setError={messages.setError}
      setNotice={messages.setNotice}
      setView={views.setView}
      setMulti={selection.setMulti}
      choose={selection.choose}
      selectNode={navigation.selectNode}
      focusOn={selection.focusOn}
      changed={inspectorSaves.changed}
      setSettings={settings.setSettings}
      setSync={sync.setSync}
      setInvestigation={shownInvestigation.setInvestigation}
      setShareOrigins={sharing.setShareOrigins}
      saveSnapshot={sharing.saveSnapshot}
      closePicker={creation.closePicker}
      clearCreate={creation.clearCreate}
      openFolder={opening.openFolder}
      createAt={creation.createAt}
      cloneInto={opening.cloneInto}
      keepCopy={syncing.keepCopy}
      nextImport={nodes.nextImport}
      pathImported={imports.pathImported}
      localImported={imports.localImported}
      openEnsemble={imports.openEnsemble}
    />
  )
}

/** The dialog that makes a playground its own investigation, or false while it is closed. */
function detachDialogOf({ dialogs, playground }: Page) {
  const { windows, hide } = dialogs
  return (
    windows.detaching && (
      <DetachPlaygroundDialog
        folder={windows.detaching}
        onCancel={() => hide('detaching')}
        onDetached={playground.detached}
      />
    )
  )
}

/** The page shown while no investigation is open. */
function StartScreen({ page }: { page: Page }) {
  const { settings, messages, dialogs, creation, opening, playground, playgrounds } = page
  const { windows, show, hide, openScanEditor } = dialogs
  const { playgroundFor } = windows
  const { playgroundRows } = playgrounds
  return (
    <StartPage
      settings={settings.settings}
      error={messages.error}
      onNew={() => show('picker', 'create')}
      onBuild={creation.createThenBuild}
      onOpen={() => show('picker', 'open')}
      onClone={() => show('cloning', 'address')}
      onScanEditor={() => openScanEditor([])}
      onOpenFolder={opening.openFolder}
      onForget={(folder) =>
        api.forgetRecent(folder).then(settings.setSettings, (err: unknown) => messages.setError(errorText(err)))
      }
      playgrounds={playgroundRows}
      onNewPlayground={(folder, name) => show('playgroundFor', { folder, name })}
      onDiscardPlayground={(folder) => show('discarding', folder)}
      onMergePlayground={(folder) => playground.startMerge(folder)}
      onDetachPlayground={(folder) => show('detaching', folder)}
      notices={<LaunchNotices />}
    >
      <SharedDialogs page={page} />
      {playgroundFor && (
        <NewPlaygroundDialog
          original={playgroundFor.name}
          folder={playgroundFor.folder}
          taken={(playgroundRows[playgroundFor.folder] ?? []).map((row) => row.name)}
          onCancel={() => hide('playgroundFor')}
          onMake={(name) => playground.makePlayground(playgroundFor.folder, name)}
        />
      )}
      {windows.discarding && (
        <DiscardPlaygroundDialog
          folder={windows.discarding}
          onCancel={() => hide('discarding')}
          onDiscarded={() => playground.discarded(false)}
        />
      )}
      {detachDialogOf(page)}
    </StartPage>
  )
}

/** The band that says this is a playground, and the dialogs for merging, detaching and discarding
 * it. */
function PlaygroundSection({ page }: { page: OpenPage }) {
  const { investigation, dialogs, opening, playground } = page
  const { windows, show, hide } = dialogs
  return (
    <>
      {investigation.playground && (
        <PlaygroundBand
          playground={investigation.playground}
          onOpenOriginal={() => opening.openFolder(investigation.playground!.original_folder)}
          onMerge={() => playground.startMerge(investigation.folder)}
          onDetach={() => show('detaching', investigation.folder)}
          onDiscard={() => show('discarding', investigation.folder)}
        />
      )}
      {investigation.playground && detachDialogOf(page)}
      {windows.merging && (
        <MergePlaygroundDialog
          folder={windows.merging.folder}
          review={windows.merging.review}
          onCancel={() => hide('merging')}
          onMerged={playground.merged}
        />
      )}
      {investigation.playground && windows.discarding && (
        <DiscardPlaygroundDialog
          folder={windows.discarding}
          onCancel={() => hide('discarding')}
          onDiscarded={() => playground.discarded(true)}
        />
      )}
    </>
  )
}

/** The canvas's toolbar. */
function CanvasToolbar({ page }: { page: Page }) {
  const { canvas, subs, openCanvas, views, energy, shownEnergy, drawer, panels } = page
  return (
    <CanvasBar
      canvas={canvas}
      subs={subs}
      openCanvas={openCanvas}
      mode={views.mode}
      filters={views.filters}
      energyOptions={energy.energyOptions}
      levelOption={shownEnergy.levelOption}
      levelKey={shownEnergy.levelKey}
      shownType={shownEnergy.shownType}
      shownView={shownEnergy.shownView}
      withBsse={energy.withBsse}
      edgeEnergies={energy.edgeEnergies}
      drawerOpen={drawer.drawerOpen}
      setCanvasId={views.setCanvasId}
      chooseMode={views.chooseMode}
      setFilters={views.setFilters}
      setEnergyLevel={energy.setEnergyLevel}
      setEnergyType={energy.setEnergyType}
      setWithBsse={energy.setWithBsse}
      setEdgeEnergies={energy.setEdgeEnergies}
      setCanvasTools={panels.setCanvasTools}
      setDrawerOpen={drawer.setDrawerOpen}
    />
  )
}

/** The error or notice line, and the offer to open an archive report a terminal wrote. */
function Banners({ page }: { page: Page }) {
  const { error, notice, setError, setNotice } = page.messages
  const { windows, show, hide } = page.dialogs
  const { archiveOffer } = windows
  return (
    <>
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
              show('archiving', { server: archiveOffer.server, run: archiveOffer.run })
              hide('archiveOffer')
            }}
          >
            Open Apply report
          </button>
          <button className="link" onClick={() => hide('archiveOffer')}>
            Dismiss
          </button>
        </div>
      )}
    </>
  )
}

/** The list of branches, nodes and species left of the canvas. */
function OutlineSection({ page }: { page: Page }) {
  const { canvas, openCanvas, selection: chosen, views, navigation, nodes, dialogs, fetching } = page
  const { selection, multi } = chosen
  const { show } = dialogs
  return (
    <Outline
      canvas={canvas}
      selectedNodeId={selection?.kind === 'node' ? selection.id : null}
      selectedBranchId={selection?.kind === 'branch' ? selection.id : null}
      openCanvas={openCanvas}
      onOpenCanvas={(id) => {
        views.setView('canvas')
        views.setCanvasId(id)
      }}
      onSelectNode={(id) => navigation.selectNode(id, true)}
      onToggleNode={navigation.toggleNode}
      selectedNodeIds={multi}
      onSelectBranch={navigation.selectBranch}
      onAdd={() => nodes.addNode()}
      onImport={() => show('importRequest', { targetId: null, files: [], position: null })}
      onAddSpecies={nodes.addSpecies}
      onImportSpecies={() => show('importRequest', { targetId: null, files: [], position: null, species: true })}
      onChanged={(branchId) => {
        fetching.reload()
        if (branchId) navigation.selectBranch(branchId)
      }}
    />
  )
}

/** The canvas itself. */
function CanvasSection({ page, handlers }: { page: Page; handlers: ReturnType<typeof useCanvasHandlers> }) {
  const { canvas, openCanvas, views, selection: chosen, canvasEnergy, tidying, groups, edits, panels, drawer } = page
  const { selection } = chosen
  const canvasSelection: Selection = selection && selection.kind !== 'branch' ? selection : null
  return (
    <ReactFlowProvider>
      <CanvasPane
        data={canvas}
        mode={views.mode}
        energy={canvasEnergy}
        filters={views.filters}
        selection={canvasSelection}
        multi={chosen.multi}
        focus={chosen.focus}
        onFocused={chosen.clearFocus}
        expanded={views.expanded}
        canvasId={openCanvas}
        onOpenSub={views.setCanvasId}
        onOpenRecord={handlers.openRecord}
        onToggleGroup={views.toggleGroup}
        onGroupLayout={edits.setGroupLayout}
        onGroupOrder={edits.orderGroup}
        onSelect={handlers.select}
        onMultiSelect={chosen.setMulti}
        onToggleNode={handlers.toggleNode}
        onConnect={handlers.connect}
        onMoveEnds={handlers.moveEnds}
        onAddNode={handlers.addNode}
        onImport={handlers.importFiles}
        onDropFiles={handlers.dropFiles}
        onPositions={handlers.dragged}
        onTidy={handlers.tidy}
        springLayout={tidying.springLayout}
        onUndoTidy={tidying.tidyUndo ? handlers.undoTidy : undefined}
        groupsToOpen={groups.shownGroups.length ? groups.groupsToOpen : undefined}
        onGroupsOpen={handlers.setGroupsOpen}
        onError={handlers.error}
        onImage={handlers.image}
        build={drawer.building}
        onBuildStep={handlers.buildStep}
        onOpenNote={edits.openNote}
        onLayoutNote={edits.layoutNote}
        tools={panels.canvasTools}
        onContextMenu={chosen.openMenu}
        asked={chosen.asked}
      />
    </ReactFlowProvider>
  )
}

/** The splitter, which drags the inspector's width, and the inspector right of it. */
function InspectorSide({ page }: { page: Page }) {
  const { canvas, selection: chosen, energy, shownEnergy, canvasEnergy, settings, remote, imports } = page
  const { labels, names, records, dialogs, fetching, messages, navigation, views, inspectorSaves } = page
  const { analyses } = page
  const { inspectorWidth, setInspectorWidth, resizing } = page.panels
  const { multiNodes, multiGroups } = multiRecords(canvas, chosen.multi)
  return (
    <>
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
        <InspectorPane
          canvas={canvas}
          multiNodes={multiNodes}
          multiGroups={multiGroups}
          {...selectedRecords(canvas, chosen.selection)}
          expanded={views.expanded}
          referenceId={energy.referenceId}
          settings={settings.settings}
          remote={remote.remote}
          localJobs={imports.localJobs}
          canvasEnergy={canvasEnergy}
          shownView={shownEnergy.shownView}
          shownType={shownEnergy.shownType}
          levelLabel={shownEnergy.levelLabel}
          labels={labels}
          names={names}
          refreshKey={records.refreshKey}
          asked={chosen.asked}
          show={dialogs.show}
          reload={fetching.reload}
          fetchRecords={fetching.fetchRecords}
          setNotice={messages.setNotice}
          choose={chosen.choose}
          selectNode={navigation.selectNode}
          selectGroup={navigation.selectGroup}
          selectBranch={navigation.selectBranch}
          selectEdge={navigation.selectEdge}
          goTo={navigation.goTo}
          focusOn={chosen.focusOn}
          setCanvasId={views.setCanvasId}
          toggleGroup={views.toggleGroup}
          setReferenceId={energy.setReferenceId}
          savedInInspector={inspectorSaves.savedInInspector}
          cleared={navigation.cleared}
          newSelectivity={analyses.newSelectivity}
          newEquilibrium={analyses.newEquilibrium}
        />
      </main>
    </>
  )
}

/** The energy drawer below the canvas; hidden rather than removed while closed. */
function DrawerSection({ page, onFigure }: { page: OpenPage; onFigure: (figure: Figure) => void }) {
  const { investigation, canvas, settings, shownEnergy, energy, selection: chosen, records, drawer } = page
  const { analyses, navigation } = page
  const { selection } = chosen
  return (
    <div hidden={!drawer.drawerOpen}>
      <EnergyDrawer
        canvas={canvas}
        settings={settings.settings}
        level={shownEnergy.levelKey}
        levelLabel={shownEnergy.levelLabel}
        bsse={shownEnergy.bsse}
        type={shownEnergy.shownType}
        referenceId={energy.referenceId}
        selectedId={selection && selection.kind !== 'edge' && selection.kind !== 'branch' ? selection.id : null}
        refreshKey={records.refreshKey}
        onPathsChange={drawer.drawerShown}
        onBuildChange={drawer.setBuilding}
        key={drawer.drawerKey}
        saved={drawer.drawerView ?? undefined}
        resumeBuild={drawer.resumeBuild}
        onResumed={() => drawer.setResumeBuild(undefined)}
        onViewChange={drawer.setDrawerView}
        onFigure={onFigure}
        investigationName={investigation.name}
        onTurnover={analyses.newTurnover}
        onSelectNode={(id) =>
          canvas.groups.some((g) => g.id === id) ? navigation.selectGroup(id) : navigation.selectNode(id, true)
        }
        onSettings={settings.setSettings}
        asked={chosen.asked}
        open={drawer.drawerOpen}
      />
    </div>
  )
}

/** The dialog that undoes the history entry chosen, by what kind of undo it takes. */
function UndoDialog({ page }: { page: Page }) {
  const { dialogs, fetching, messages, playground } = page
  const { windows, hide } = dialogs
  const entry = windows.undoing
  if (!entry) return null
  const close = () => hide('undoing')
  const undone = () => {
    hide('undoing')
    fetching.reload()
  }
  if (entry.undo === 'merge') return <UndoMergeDialog entry={entry} onClose={close} onDone={playground.mergeUndone} />
  if (entry.undo === 'archive') {
    return (
      <UndoArchiveDialog
        entry={entry}
        onClose={close}
        onDone={() => {
          undone()
          messages.setNotice('Undid the archive report: the outputs have their old origins again.')
        }}
      />
    )
  }
  if (entry.undo === 'node_merge') {
    return (
      <UndoNodeMergeDialog
        entry={entry}
        onClose={close}
        onDone={(result) => {
          undone()
          messages.setNotice(`Undid the merge: “${result.from_label}” is back.`)
        }}
      />
    )
  }
  return <UndoImportDialog entry={entry} onClose={close} onDone={undone} />
}

/** The History view. */
function HistoryView({ page }: { page: Page }) {
  const { history, labels, names, navigation, dialogs } = page
  return (
    <main className="main history-view">
      <h2>Investigation history</h2>
      <HistoryList
        entries={history.history}
        labels={labels}
        names={names}
        onSelect={(id) => navigation.selectNode(id, true)}
        onUndo={(entry) => dialogs.show('undoing', entry)}
        older={{ asked: history.historyAsked, ask: history.setHistoryAsked }}
      />
      <UndoDialog page={page} />
    </main>
  )
}

/** The middle of the page: the canvas with its outline, inspector and drawer, the analyses or the
 * history. */
function WorkArea({ page, handlers }: { page: OpenPage; handlers: ReturnType<typeof useCanvasHandlers> }) {
  const { workReady, views, canvas, settings, energy, shownEnergy, records, navigation, fetching, drawer } = page
  if (!workReady) return <div className="work-column" aria-busy="true" />
  if (views.view === 'canvas') {
    return (
      <div className="work-column">
        <div className="workspace">
          <OutlineSection page={page} />
          <CanvasSection page={page} handlers={handlers} />
          <InspectorSide page={page} />
        </div>
        <DrawerSection page={page} onFigure={handlers.figure} />
      </div>
    )
  }
  if (views.view === 'analyses') {
    return (
      <AnalysesView
        key={views.openAnalysis ?? ''}
        canvas={canvas}
        settings={settings.settings}
        energyOptions={energy.energyOptions}
        defaultLevel={shownEnergy.levelKey}
        refreshKey={records.refreshKey}
        openId={views.openAnalysis}
        onSelectNode={(id) => navigation.selectNode(id, true)}
        onChanged={fetching.reload}
        onOpenProfile={(id) => {
          // D190: The drawer starts anew on that profile, open below the canvas.
          drawer.restartOn((current) => ({ tab: current?.tab ?? 'profile', profile_id: id }))
          drawer.setDrawerOpen(true)
          views.setView('canvas')
        }}
        asked={page.selection.asked}
      />
    )
  }
  return <HistoryView page={page} />
}

/** Offers to apply the archive report a terminal named, with the run it belongs to if known. */
function offerArchiveReport({ dialogs, shownInvestigation, investigation }: OpenPage, server: string, path: string) {
  const offer = (run: number | null) => {
    // Not in another investigation, opened before the answer came.
    if (shownInvestigation.identity.current === investigation.folder) dialogs.show('archiveOffer', { server, run })
  }
  void api.archiveState().then(
    (found) => offer(runOfReport(found.runs, server, path)?.id ?? null),
    () => offer(null),
  )
}

/** The side panel (Claude and the SSH servers), and the build dialog it opens. */
function SideSection({ page }: { page: OpenPage }) {
  const { investigation, panels, remote, dialogs, playground, build } = page
  const { windows, show, hide, inspect, openScanEditor } = dialogs
  return (
    <>
      <SidePanel
        key={investigation.folder}
        tab={panels.sideTab}
        onTab={panels.setSideTab}
        remote={remote.remote}
        onRemoteChanged={remote.loadRemote}
        onImportFrom={(server) => show('remoteFiles', server)}
        onInspect={inspect}
        onScanEditor={openScanEditor}
        onArchive={(server) => show('archiving', { server: server.id, run: null })}
        onArchiveReport={(server, path) => offerArchiveReport(page, server, path)}
        onCwd={remote.followCwd}
        playground={investigation.playground != null}
        onPlaygroundFirst={(job_limit, cloud, saga_jobs) =>
          playground.makePlayground(investigation.folder, null, false, false, { job_limit, cloud, saga_jobs })
        }
        build={build.buildRun?.folder === investigation.folder ? build.buildRun : null}
        onBuildTaken={() => build.setBuildRun(null)}
        onBuildMechanism={(kind) => show('building', kind)}
      />
      {windows.building && (
        <BuildDialog
          kind={windows.building}
          playground={investigation.playground != null}
          onCancel={() => hide('building')}
          onStart={build.startBuild}
        />
      )}
    </>
  )
}

/** The keyboard shortcuts, the right-click menu, the command palette and the shortcut list. */
function Overlays({ page }: { page: OpenPage }) {
  const { windows, show, hide } = page.dialogs
  return (
    <>
      <KeyListener onKey={(event) => handleKey(event, page)} />
      {windows.menu && (
        <ContextMenu
          key={`${windows.menu.x},${windows.menu.y}`}
          x={windows.menu.x}
          y={windows.menu.y}
          content={() => menuContent(menuContextOf(page), windows.menu)}
          onClose={() => hide('menu')}
        />
      )}
      {windows.palette && (
        <CommandPalette
          build={() => paletteEntries(paletteContextOf(page))}
          onClose={() => hide('palette')}
          onShortcuts={() => show('shortcuts', true)}
        />
      )}
      {windows.shortcuts && <ShortcutsDialog onClose={() => hide('shortcuts')} />}
    </>
  )
}

function App() {
  const page = useAppPage()
  const canvasHandlers = useCanvasHandlers(page)
  usePageCommands(page.claude.commands, (action, params, commandId) => runPageCommand(page, action, params, commandId))
  const { investigation, settings, dialogs, views, workReady, imports, panels, remote, sync, syncing, nodes } = page

  if (investigation === undefined) return <p className="loading">Connecting to backend…</p>
  if (investigation === null) return <StartScreen page={page} />

  const open: OpenPage = { ...page, investigation }
  return (
    <Displays hydrogens={settings.settings?.hydrogens ?? 'all'} sterics={settings.stericColours} scanEditor={dialogs.openScanEditor}>
      <div className="app">
        <AppBar
          investigation={investigation}
          view={views.view}
          menuItems={investigationItems(menuContextOf(open))}
          runningLocal={imports.runningLocal}
          sideTab={panels.sideTab}
          remote={remote.remote}
          sync={sync.sync}
          syncing={sync.syncing}
          show={dialogs.show}
          setView={views.setView}
          openScanEditor={dialogs.openScanEditor}
          setSideTab={panels.setSideTab}
          syncNow={syncing.syncNow}
          openSettings={nodes.openSettings}
        />
        <PlaygroundSection page={open} />
        {views.view === 'canvas' && workReady && <CanvasToolbar page={page} />}
        {dialogs.windows.shuttingDown && <ShutDownDialog onClose={() => dialogs.hide('shuttingDown')} />}
        <LaunchNotices />
        <Banners page={page} />
        <div className="app-body">
          <WorkArea page={open} handlers={canvasHandlers} />
          <SideSection page={open} />
        </div>
        <SharedDialogs page={page} />
        <Overlays page={open} />
      </div>
    </Displays>
  )
}

export default App
