import {
  api,
  energyTypeName,
  STATUSES,
  type EnergyOptions,
  type EnergyType,
  type Group,
  type Node,
  type RemoteStatus,
  type ScanEditorTarget,
  type Settings,
  type SubInvestigation,
  type Transition,
} from './api'
import {
  branchName,
  edgeItems,
  endLabel,
  groupItems,
  investigationItems,
  nodeItems,
  nodeOrSpeciesName,
  selectionItems,
  stepName,
  subItems,
  type InspectorSelection,
  type MenuContext,
} from './appMenus'
import { cardEnergy, minus } from './cardEnergy'
import { hiddenCount, NO_FILTERS, openProposals, type Filters, type ViewMode } from './canvasView'
import type { PaletteEntry } from './commands'
import type { CanvasEnergy } from './components/Canvas'
import type { DrawerPath } from './components/EnergyDrawer'
import type { MenuItem } from './components/MoreMenu'
import type { SideTab } from './components/SidePanel'
import { HPC, hpcLabel } from './hpc'
import type { IconName } from './icons'
import { SETTINGS_SECTIONS } from './settingsSections'
import { contentsText, placeText, subName } from './subCanvas'
import { TIDY_MODES } from './tidy'
import { errorText, stepOf } from './util'

/** The menus' context, and what only the palette lists. */
export type PaletteContext = MenuContext & {
  // What is selected and shown.
  selectedNode: Node | undefined
  selectedGroup: Group | undefined
  selectedSub: SubInvestigation | undefined
  selectedEdge: Transition | undefined
  view: 'canvas' | 'history' | 'analyses'
  mode: ViewMode
  filters: Filters
  edgeEnergies: boolean
  energyOptions: EnergyOptions | null
  levelOption: EnergyOptions['levels'][number] | null
  levelKey: string | null
  shownType: EnergyType
  withBsse: boolean
  canvasEnergy: CanvasEnergy
  drawerOpen: boolean
  drawerPaths: DrawerPath[]
  sideTab: SideTab | null
  remote: RemoteStatus | null
  settings: Settings | null
  groupsItems: MenuItem[]

  // What only the palette runs.
  chooseMode: (mode: ViewMode) => void
  setFilters: (filters: Filters) => void
  setEdgeEnergies: (show: boolean) => void
  setEnergyLevel: (level: string) => void
  setEnergyType: (type: EnergyType) => void
  setWithBsse: (withBsse: boolean) => void
  setSideTab: (tab: SideTab | null) => void
  setSettings: (settings: Settings) => void
  addSpecies: () => void
  setOpenAnalysis: (id: string | null) => void
  openScanEditor: (targets: ScanEditorTarget[]) => void
  openSettings: (section?: string) => void
  selectNode: (id: string, centre: boolean) => void
  selectBranch: (id: string) => void
  choose: (selection: InspectorSelection) => void
  focusOn: (id: string) => void
}

/** D184: the palette's entries: the selection's commands first, then the app's; the nodes,
 * branches and steps. A command's submenu is one entry per choice. */
// oxlint-disable-next-line complexity
export function paletteEntries(app: PaletteContext): PaletteEntry[] {
  const {
    investigation, canvas, subs, multiNodes, multiGroups, multiSubs, selectedNode, selectedGroup, selectedSub,
    selectedEdge, view, setView, mode, chooseMode, filters, setFilters, edgeEnergies, setEdgeEnergies, energyOptions,
    levelOption, levelKey, setEnergyLevel, shownType, setEnergyType, withBsse, setWithBsse, canvasEnergy, drawerOpen,
    setDrawerOpen, drawerPaths, sideTab, setSideTab, remote, settings, setSettings, setError, groupsItems, tidyUndo,
    undoTidy, ask, addNode, addSpecies, show, setOpenAnalysis, openScanEditor, openSettings, selectNode,
    selectBranch, choose, focusOn, setCanvasId,
    setSelection, setMulti,
  } = app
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
  if (multiNodes.length + multiGroups.length + multiSubs.length >= 2) fromMenu('Selection', selectionItems(app))
  else if (selectedNode) fromMenu(nodeOrSpeciesName(selectedNode), nodeItems(app, selectedNode))
  else if (selectedGroup) fromMenu(selectedGroup.label || 'Group', groupItems(app, selectedGroup))
  else if (selectedSub) fromMenu(subName(selectedSub), subItems(app, selectedSub))
  else if (selectedEdge)
    fromMenu(
      `${endLabel(canvas, selectedEdge.source_id)} → ${endLabel(canvas, selectedEdge.target_id)}`,
      edgeItems(app, selectedEdge),
    )

  const onCanvas = (run: () => void) => () => {
    setView('canvas')
    run()
  }
  command('add-node', 'Add node', 'plus', onCanvas(() => addNode()))
  const importFiles = () => show('importRequest', { targetId: null, files: [], position: null })
  command('import', 'Import output files…', 'upload', importFiles, { keywords: 'Gaussian ORCA xTB CREST' })
  command('add-species', 'Add free species', 'plus', addSpecies)
  command('import-species', 'Import free species…', 'upload', () =>
    show('importRequest', { targetId: null, files: [], position: null, species: true }),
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
  if (!investigation.playground) command('cloud-jobs', 'Cloud jobs', 'cloud', () => show('jobs', true))
  command('local-jobs', 'Local jobs', 'flask', () => show('localJobs', true))
  command('claude', sideTab === 'claude' ? 'Hide the Claude panel' : 'Claude panel', 'spark', () =>
    setSideTab(sideTab === 'claude' ? null : 'claude'),
  )
  if (!investigation.read_only)
    command('build-mechanism', 'Build mechanism from folder…', 'spark', () => show('building', 'folder'), {
      keywords: 'Claude playground outputs import link',
    })
  if (!investigation.read_only)
    command('build-from-paper', 'Build mechanism from a paper…', 'book', () => show('building', 'paper'), {
      keywords: 'Claude playground PDF supporting information literature reported energies',
    })
  if (remote?.enabled)
    command('hpc', hpcLabel(remote.servers), 'terminal', () => {
      const first = remote.servers.find((server) => server.connected)
      setSideTab(first?.id ?? HPC)
    }, { keywords: 'cluster server ssh Saga' })
  for (const item of investigationItems(app))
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
  command('shortcuts', 'Keyboard shortcuts', 'keyboard', () => show('shortcuts', true), { shortcut: '?' })

  for (const node of [...canvas.nodes, ...canvas.species]) {
    const energy = node.kind === 'species' ? null : cardEnergy(canvasEnergy, node.id)
    const branch = branchName(canvas, node.branch_id)
    const place = node.kind === 'species' ? '' : placeText(canvas, node.id)
    const detail = [
      node.kind === 'species' ? 'free species' : stepName(canvas, stepOf(node, canvas.groups)),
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
        stepName(canvas, stepOf(node, canvas.groups)),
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
    const members = canvas.nodes.filter((n) => stepOf(n, canvas.groups) === step.id && !n.on_edge)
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
