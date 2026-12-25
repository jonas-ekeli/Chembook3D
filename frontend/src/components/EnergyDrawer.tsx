import { useEffect, useLayoutEffect, useMemo, useRef, useState, type Dispatch, type ReactNode, type RefObject, type SetStateAction } from 'react'
import { useTheme } from '../theme'
import {
  api,
  ApiError,
  captureInvestigation,
  energyTypeName,
  type Branch,
  type Canvas,
  type EnergyTable,
  type EnergyType,
  type Node,
  type EnergyProfile,
  type PathAlternative,
  type PathChoice,
  type Pathway,
  type PathPlacement,
  type PathShift,
  type ProfilePath,
  type ProfileCandidate,
  type ProfilePoint,
  type Profiles,
  type ProfileRequest,
  type Settings,
  type ViewState,
} from '../api'
import { Icon } from '../icons'
import { figureOf } from '../profileFigure'
import {
  pathwayColours,
  pathwayLabels,
  pathwayLegend,
  profilePngBlob,
  profileSvgBlob,
  saveProfilePng,
  saveProfileSvg,
  styleOf,
} from '../profileStyle'
import {
  candidateKey,
  offeredWays,
  wayEnergy,
  wayPoints,
  type BuildSide,
  type CanvasBuild,
  type Offered,
  type WayEnergy,
} from '../canvasBuild'
import { closesCycle, csvTitle, downloadBlob, errorText, fileName } from '../util'
import { EmptyState } from './EmptyState'
import { EnergyNotes } from './EnergyNotes'
import { EnergyTableView } from './EnergyTableView'
import { GModelBadge } from './GModelBadge'
import { ConfirmDialog } from './ConfirmDialog'
import { ContextMenu, type MenuHeading } from './ContextMenu'
import { Menu, type MenuItem } from './MoreMenu'
import { ProfileChart, SCREEN_TEXT } from './ProfileChart'
import { ProfileStyleDialog } from './ProfileStyleDialog'
import { PathwayColour } from './PathwayColour'
import { CompareStericsDialog } from './Sterics'
import { useRequest, type Request } from '../commands'
import { placeText } from '../subCanvas'


type Choice = Omit<PathChoice, 'transition_id'>
/** D314: what one step can be swapped for, and the ways on from it and in to it, from the
 * server; `on` and `into` are null where the pathway itself lists them (its last and first step). */
type StepWays = {
  swaps: PathAlternative[]
  on: Choice[] | null
  into: Choice[] | null
}
/** The two entries of a step's actions that the panel shows as its move row instead. */
const MOVE_ENTRY = 'Move along the axis'
const RESET_ENTRY = 'Put every step back'
type Path = {
  ids: string[]
  /** The ways on from the last node, and (D228) the ways in to the first. */
  choices: Choice[]
  before: Choice[]
  branchId: string | null
  shown: boolean
  shifts: PathShift[]
  /** D195: the colour the user chose; null: the branch's. */
  colour: string | null
  /** D344: the pathway being built on the canvas, at most one; never saved. */
  building: boolean
  /** D344: the transitions between its nodes, from the server; empty until it has said. */
  transitions: string[]
}

/** D190: a saved profile's pathways in the drawer's form; the choices are asked for (D189).
 * D221: those that lost a node come last; they are listed, not drawn, and saved as they are. */
const pathsOf = (profile: EnergyProfile | undefined): Path[] =>
  [...(profile?.paths ?? []), ...(profile?.lost ?? [])].map((path) => ({
    ids: path.ids,
    choices: [],
    before: [],
    branchId: path.branch_id,
    shown: path.shown,
    shifts: path.shifts ?? [],
    colour: path.colour ?? null,
    building: false,
    transitions: [],
  }))
/** D190: what is saved of the pathways; never the choices. */
const storedOf = (paths: Path[]): ProfilePath[] =>
  paths.map((path) => ({ ids: path.ids, branch_id: path.branchId, shown: path.shown, shifts: path.shifts, colour: path.colour }))

/** A pathway as the read-only copy exports it (D79, A30), with its steps moved along the axis
 * (D194) and the colour chosen for it (D195); neither in copies made before. */
export type DrawerPath = { ids: string[]; branch_id: string | null; shifts?: PathShift[]; colour?: string | null }

/** D194: how far one step may be moved, in columns (the backend's `energy_profiles.MAX_SHIFT`). */
const MAX_SHIFT = 20

/** D194: `path`'s shifts with the step at `at` moved `delta` columns later (earlier when negative);
 * a step is never moved before where the pathway puts it. */
function shifted(shifts: PathShift[], at: number, delta: number): PathShift[] {
  const by = Math.min(MAX_SHIFT, Math.max(0, (shifts.find((shift) => shift.at === at)?.by ?? 0) + delta))
  const rest = shifts.filter((shift) => shift.at !== at)
  return (by ? [...rest, { at, by }] : rest).sort((first, second) => first.at - second.at)
}

/** D105: the drawer as the investigation remembers it. */
export type DrawerView = Omit<ViewState['drawer'], 'open'>

// D106: the drawer's height and whether its pathways list shows, remembered by the browser.
const LAYOUT = 'chembook3d.drawer'
type Layout = { height: number; pathways: boolean }
const DEFAULT_LAYOUT: Layout = { height: 380, pathways: true }

function loadLayout(): Layout {
  try {
    const stored = JSON.parse(localStorage.getItem(LAYOUT) ?? 'null') as Partial<Layout> | null
    return {
      height: typeof stored?.height === 'number' ? stored.height : DEFAULT_LAYOUT.height,
      pathways: stored?.pathways !== false,
    }
  } catch {
    return DEFAULT_LAYOUT
  }
}

/** Between a strip that still shows the drawer's head and most of the window. */
function drawerHeight(height: number): number {
  return Math.round(Math.min(Math.max(180, window.innerHeight - 140), Math.max(180, height)))
}

// Zoom steps of the profile, as a share of the figure's own size (D106).
const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]
const clampZoom = (zoom: number) => Math.min(4, Math.max(0.5, zoom))

type DrawerTab = 'profile' | 'table'
type SetError = (error: string | null) => void
type SetLayout = Dispatch<SetStateAction<Layout>>

/** A pathway with its place among the profile's pathways, its colour and its name. */
type NamedPath = { path: Path; at: number; colour: string; name: string; branched: boolean }
/** D314: the step chosen for the panel, by its pathway's place, its place on it and its node. */
type Picked = { index: number; at: number; id: string }
/** The chosen step where it is now. */
type ChosenStep = { entry: NamedPath; at: number }
/** D228, D314: the open menu of one step. `key` is the pathway's nodes and the step when it
 * opened; `ways` is what the step can do, once it is known. */
type StepMenu = { x: number; y: number; index: number; at: number; key: string; ways: StepWays | null }
/** D221: what the list last did on its own account: a pathway removed (which Undo puts back
 * where it was) or one not added because the profile has it already. */
type Notice = { text: string; undo?: { path: Path; at: number } }
type Result = {
  key: string
  request: string
  profiles?: Profiles
  table?: EnergyTable
  error?: string
}
/** How the drawn pathways look on the figure, one entry of each list per pathway. */
type Series = { colours: string[]; names: string[]; shifts: PathShift[][]; chosen: (string | null)[] }

/** A new pathway, shown on the figure, from the server's answer. */
const newPath = (found: Pathway, branchId: string | null, shifts: PathShift[] = []): Path => ({
  ids: found.path,
  choices: found.choices,
  before: found.before ?? [],
  branchId,
  shown: true,
  shifts,
  colour: null,
  building: false,
  transitions: found.transitions ?? [],
})

/** What the server's answer about a pathway puts into it. */
const answerOf = (found: Pathway): Pick<Path, 'ids' | 'choices' | 'before' | 'transitions'> => ({
  ids: found.path,
  choices: found.choices,
  before: found.before ?? [],
  transitions: found.transitions ?? [],
})

/** D344: `paths` with none being built but the one at `index`; no index: none. */
const buildingOnly = (paths: Path[], index?: number): Path[] =>
  paths.map((path, i) => (path.building === (i === index) ? path : { ...path, building: i === index }))

/** D344: `paths` with `path` added after them; it takes the build over when it is being built. */
const withPathway = (paths: Path[], path: Path): Path[] => [
  ...(path.building ? buildingOnly(paths) : paths),
  path,
]

/** D221: `paths` with the one through `ids`, asked to be added again, shown; D344: and built when
 * the one asked for was to be. */
function shownAgain(paths: Path[], ids: string[], building: boolean): Path[] {
  const key = JSON.stringify(ids)
  const index = paths.findIndex((path) => JSON.stringify(path.ids) === key)
  if (index < 0) return paths
  const next = paths[index].shown ? paths : paths.map((path, i) => (i === index ? { ...path, shown: true } : path))
  return building ? buildingOnly(next, index) : next
}

/** D81: a pathway's structures in order, each once; a group counts through its representative. */
function pathwayNodes(canvas: Canvas, ids: string[]): Node[] {
  const found: Node[] = []
  for (const id of ids) {
    const group = canvas.groups.find((candidate) => candidate.id === id)
    const node = canvas.nodes.find((candidate) => candidate.id === (group ? group.representative_id : id))
    if (node?.xyz && !found.includes(node)) found.push(node)
  }
  return found
}

/** The profile's pathways sorted into those listed, those that lost a node and those drawn, with
 * how the drawn ones look. */
function describePathways(
  canvas: Canvas,
  branches: Map<string, Branch>,
  labels: Map<string, string>,
  paths: Path[],
  style: ReturnType<typeof styleOf>,
) {
  const named: NamedPath[] = paths.map((path, at) => ({
    path,
    at,
    ...pathwayLegend(canvas, branches, labels, path.ids, path.branchId, at),
  }))
  // Records can be deleted elsewhere; a pathway that lost a node is set apart (D221): it is
  // listed with what is left of it, and never drawn.
  const listed = named.filter(({ path }) => path.ids.every((id) => labels.has(id)))
  const lost = named.filter(({ path }) => !path.ids.every((id) => labels.has(id)))
  // D190: only the ticked ones are drawn, valued and exported.
  const drawn = listed.filter(({ path }) => path.shown)
  const livePaths = drawn.map(({ path }) => path)
  const series: Series = {
    colours: drawn.map(({ colour }) => colour),
    names: drawn.map(({ name }) => name),
    shifts: drawn.map(({ path }) => path.shifts),
    chosen: drawn.map(({ path }) => path.colour),
  }
  // D195: each pathway's swatch in the colour it is drawn in (a hidden one: as if alone). A
  // pathway keeps its colour whether shown or not.
  const drawnColours = pathwayColours(series.colours, style, series.chosen)
  const swatchOf = (at: number, colour: string, path: Path) => {
    const position = drawn.findIndex((entry) => entry.at === at)
    if (position >= 0) return drawnColours[position]
    return path.colour ?? pathwayColours([colour], style)[0]
  }
  const onPaths = new Set(livePaths.flatMap((path) => path.ids))
  return { listed, lost, drawn, livePaths, series, swatchOf, onPaths }
}
type Pathways = ReturnType<typeof describePathways>

/** The chosen step where it is now (A228): its own place while that still holds the node (a step
 * moved, the pathway grown at its end), else wherever the node went (the pathway grown at its
 * start, cut); null once it is gone, and the list is shown again. */
function findStep(listed: NamedPath[], picked: Picked | null): ChosenStep | null {
  if (!picked) return null
  const entry = listed.find(({ at }) => at === picked.index)
  if (!entry) return null
  const found = entry.path.ids[picked.at] === picked.id ? picked.at : entry.path.ids.indexOf(picked.id)
  return found < 0 ? null : { entry, at: found }
}

/** D205: the node or group the profile's pathways are relative to. The profile's own (`kept`)
 * while it is on a shown pathway. Without one: the cards' reference when it is on a shown
 * pathway, else the first node shown, which then becomes the profile's own. */
function profileReference(
  kept: string | null,
  cardsReference: string | null,
  onPaths: Set<string>,
  livePaths: Path[],
): string | null {
  if (kept && onPaths.has(kept)) return kept
  if (!kept && cardsReference && onPaths.has(cardsReference)) return cardsReference
  return livePaths[0]?.ids[0] ?? null
}

/** What to ask the server to compute for the drawn pathways; null when there is nothing to. */
function profileRequest({
  livePaths,
  reference,
  level,
  type,
  unit,
  bsse,
}: {
  livePaths: Path[]
  reference: string | null
  level: string | null
  type: EnergyType
  unit: ProfileRequest['unit']
  bsse: boolean
}): ProfileRequest | null {
  if (!level || !livePaths.length) return null
  return {
    paths: livePaths.map((path) => path.ids),
    reference_id: reference,
    level,
    type,
    unit,
    ...(bsse ? { bsse } : {}),
  }
}

/** D314: what the step at `at` can be swapped for and the ways on and in that its pathway does
 * not list itself (the pathway lists those of its last and first step). The ways on leave out
 * the node that is the next step already, the ways in the one before. */
function loadWays(path: Path, at: number): Promise<StepWays> {
  const last = path.ids.length - 1
  const swaps = api.pathwayAlternatives(path.ids, at).catch(() => [] as PathAlternative[])
  const on =
    at === last
      ? Promise.resolve(null)
      : api.extendPathway(path.ids.slice(0, at + 1), path.branchId, false).then(
          (found) => found.choices.filter((choice) => choice.node_id !== path.ids[at + 1]),
          () => [] as Choice[],
        )
  const into =
    at === 0
      ? Promise.resolve(null)
      : api.extendPathway(path.ids.slice(at), path.branchId, false, true).then(
          (found) => found.before ?? [],
          () => [] as Choice[],
        )
  return Promise.all([swaps, on, into]).then(([swapList, onList, intoList]) => ({
    swaps: swapList,
    on: onList,
    into: intoList && intoList.filter((choice) => choice.node_id !== path.ids[at - 1]),
  }))
}

/** What says which choice this is: a group, or the group a node is in (D108). */
function kindOf(choice: { kind?: string; group_label?: string | null }): string | undefined {
  if (choice.kind === 'group') return 'group'
  return choice.group_label ? `in ${choice.group_label}` : undefined
}

/** What says a choice apart in a list of choices: a group or its group, where it is inside a
 * sub-investigation (D193), and that its arrow is drawn the other way (D228). */
function asideOf(canvas: Canvas, choice: Choice): string | undefined {
  const parts = [kindOf(choice), placeText(canvas, choice.node_id), choice.against ? 'against the arrow' : undefined]
  return parts.filter(Boolean).join(' · ') || undefined
}

/** What a step's actions work with: the records to name things by, and what they can do. */
type StepTools = {
  canvas: Canvas
  labels: Map<string, string>
  replace: (index: number, next: Path) => void
  setPicked: Dispatch<SetStateAction<Picked | null>>
  choose: (index: number, at: number, path: Path) => void
  addPath: (path: Path) => void
  continueWith: (index: number, path: Path, at: number, choice: Choice) => unknown
  startBefore: (index: number, path: Path, at: number, choice: Choice | null) => unknown
}

/** One step of a pathway: the pathway's place in the profile and its name, the step's place on
 * it, and what the server says the step can do (null until it is known). */
type Step = { index: number; at: number; path: Path; name: string; ways: StepWays | null }

/** Changes the step's pathway; its ways on and in are asked for again. */
function changePath(tools: StepTools, { index, path }: Step, next: Partial<Path>) {
  tools.replace(index, { ...path, choices: [], before: [], transitions: [], ...next })
}

/** A submenu entry for each way on or in. */
function choiceItems(canvas: Canvas, choices: Choice[], take: (choice: Choice) => void): MenuItem[] {
  return choices.map((choice) => ({ label: choice.label, aside: asideOf(canvas, choice), onSelect: () => take(choice) }))
}

/** What "Continue with" says about the ways `on` (null: still being asked for). */
function continueTitle(on: Choice[] | null, isLast: boolean, cycle: boolean): string {
  if (on === null) return 'Looking for the ways on'
  if (on.length) {
    return isLast
      ? 'Take a way on: the pathway goes on'
      : 'Take a way on: a new pathway, the steps up to this one and then that way'
  }
  return cycle && isLast ? 'The cycle is closed: nothing goes on from here' : 'Nothing leads on from this step'
}

/** "Continue with": the ways on from the step. */
function continueItem(tools: StepTools, { index, at, path, ways }: Step): MenuItem {
  const last = path.ids.length - 1
  const on = at === last ? path.choices : (ways?.on ?? null)
  const take = (choice: Choice) => tools.continueWith(index, path, at, choice)
  return {
    label: 'Continue with',
    onSelect: () => undefined,
    items: on?.length ? choiceItems(tools.canvas, on, take) : undefined,
    disabled: !on?.length,
    aside: on === null ? '…' : undefined,
    title: continueTitle(on, at === last, closesCycle(path.ids)),
  }
}

/** What "Start before" says about the ways in (null: still being asked for). */
function startBeforeTitle(into: Choice[] | null, isFirst: boolean): string {
  if (into === null) return 'Looking for the ways in'
  if (!into.length) return 'Nothing leads in to this step'
  return isFirst
    ? 'Take a way in: the pathway grows at its start'
    : 'Take a way in: a new pathway, that way and then the steps from this one'
}

/** The entry of "Start before" that walks back along the arrows without choosing a way. */
function farBackItem(tools: StepTools, { index, at, path }: Step): MenuItem {
  // One arrow in, and the walk goes back from here along it, as far as it can.
  const alongIn = path.before.filter((choice) => !choice.against).length
  return {
    label: 'As far back as the arrows lead',
    disabled: alongIn !== 1,
    title:
      alongIn === 1
        ? 'Go back along the one arrow that leads in, and on while it is the only one'
        : 'It would add nothing: no arrow, or several, lead in to this step',
    onSelect: () => tools.startBefore(index, path, at, null),
  }
}

/** "Start before": the ways in to the step. */
function startBeforeItem(tools: StepTools, step: Step): MenuItem {
  const { index, at, path, ways } = step
  const into = at === 0 ? path.before : (ways?.into ?? null)
  const take = (choice: Choice) => tools.startBefore(index, path, at, choice)
  return {
    label: 'Start before',
    onSelect: () => undefined,
    items: into?.length
      ? [
          // Only on the first step: from a later one the walk back would retrace the
          // pathway's own steps.
          ...(at === 0 ? [farBackItem(tools, step)] : []),
          ...choiceItems(tools.canvas, into, take),
        ]
      : undefined,
    disabled: !into?.length,
    aside: into === null ? '…' : undefined,
    title: startBeforeTitle(into, at === 0),
  }
}

/** What "Swap for" says about what else fits here (null: still being asked for). */
function swapTitle(swaps: PathAlternative[] | null): string {
  if (swaps === null) return 'Looking for what fits here'
  return swaps.length
    ? 'Another conformer, the group, or any node the arrows join to the steps before and after'
    : 'Nothing else is joined to the steps before and after this one'
}

/** "Swap for": what else fits at the step. */
function swapItem(tools: StepTools, step: Step, ownGroup: string | undefined): MenuItem {
  const { index, at, ways } = step
  const swaps = ways?.swaps ?? null
  const take = (swap: PathAlternative) => {
    changePath(tools, step, { ids: swap.path })
    // The panel stays on the step, now the node swapped in.
    tools.setPicked((picked) =>
      picked && picked.index === index && picked.at === at ? { ...picked, id: swap.path[at] } : picked,
    )
  }
  return {
    label: 'Swap for',
    onSelect: () => undefined,
    items: swaps?.length
      ? swaps.map((swap) => ({
          label: swap.label,
          // The step's own group is said in the heading; only another group is named here.
          aside: swap.kind === 'node' && swap.group_label === ownGroup ? undefined : kindOf(swap),
          onSelect: () => take(swap),
        }))
      : undefined,
    disabled: !swaps?.length,
    aside: swaps === null ? '…' : undefined,
    title: swapTitle(swaps),
  }
}

/** "Branch off here": a second pathway that shares the steps up to this one. */
function branchOffItem(tools: StepTools, { at, path }: Step): MenuItem {
  const last = path.ids.length - 1
  return {
    label: 'Branch off here',
    disabled: at === last,
    title:
      at === last
        ? 'This is the last step: take a way on first, then branch off here to take another'
        : 'A new pathway with the steps up to this one, to go another way on from here',
    onSelect: () =>
      tools.addPath({
        ids: path.ids.slice(0, at + 1),
        choices: [],
        before: [],
        branchId: null,
        shown: true,
        shifts: path.shifts.filter((shift) => shift.at <= at),
        colour: null,
        building: false,
        transitions: [],
      }),
  }
}

/** Makes the step the first one: a cycle is turned round, another pathway is cut. */
function startHere(tools: StepTools, step: Step) {
  const { at, path } = step
  const last = path.ids.length - 1
  if (closesCycle(path.ids)) {
    const turned = [...path.ids.slice(at, last), ...path.ids.slice(0, at), path.ids[at]]
    return changePath(tools, step, { ids: turned, shifts: [] })
  }
  changePath(tools, step, {
    ids: path.ids.slice(at),
    shifts: path.shifts.filter((shift) => shift.at > at).map((shift) => ({ ...shift, at: shift.at - at })),
  })
}

/** The two entries that shorten the pathway to start or to end at the step. */
function trimItems(tools: StepTools, step: Step): MenuItem[] {
  const { at, path } = step
  const last = path.ids.length - 1
  const cycle = closesCycle(path.ids)
  return [
    {
      label: cycle ? 'Start the cycle here' : 'Start the pathway here',
      separated: true,
      disabled: at === 0 || (cycle && at === last),
      title: cycle ? 'The same cycle, drawn from this step round to it again' : 'Drop the steps before this one',
      onSelect: () => startHere(tools, step),
    },
    {
      label: 'End the pathway here',
      disabled: at === last,
      title: 'Drop the steps after this one; every way on from here is offered again',
      onSelect: () =>
        changePath(tools, step, {
          ids: path.ids.slice(0, at + 1),
          shifts: path.shifts.filter((shift) => shift.at <= at),
        }),
    },
  ]
}

/** D194: the entries about where the step is along the axis of the figure. */
function moveItems(tools: StepTools, { index, at, path }: Step): MenuItem[] {
  const by = path.shifts.find((shift) => shift.at === at)?.by ?? 0
  const move: MenuItem = {
    label: MOVE_ENTRY,
    separated: true,
    aside: by ? `+${by}` : undefined,
    title: 'Move this step, and every step after it, later along the axis of the figure (D194)',
    onSelect: () => tools.choose(index, at, path),
  }
  if (!path.shifts.length) return [move]
  const reset: MenuItem = {
    label: RESET_ENTRY,
    title: 'Put every step of this pathway back where the pathway places it',
    onSelect: () => tools.replace(index, { ...path, shifts: [] }),
  }
  return [move, reset]
}

/** D228, D314: every action of one step of a pathway, as the entries of its right-click menu and
 * (the move entries aside) the buttons of its panel, so the two never differ. */
function stepActions(tools: StepTools, step: Step): { label: string; heading: MenuHeading; items: MenuItem[] } {
  const { canvas, labels } = tools
  const { at, path, name } = step
  const label = labels.get(path.ids[at]) ?? ''
  const group = canvas.groups.find((candidate) => candidate.id === path.ids[at] || candidate.member_ids.includes(path.ids[at]))
  const ownGroup = group ? labels.get(group.id) : undefined
  const items: MenuItem[] = [
    continueItem(tools, step),
    startBeforeItem(tools, step),
    swapItem(tools, step, ownGroup),
    branchOffItem(tools, step),
    ...trimItems(tools, step),
    ...moveItems(tools, step),
  ]
  const where = group && group.id !== path.ids[at] ? `, in ${ownGroup}` : ''
  return { label: `Step ${label}`, heading: { title: label, detail: `step ${at + 1} of ${name}${where}` }, items }
}

/** D228: what the open step menu shows; null once the pathway has changed under it. */
function stepMenuContent(tools: StepTools, listed: NamedPath[], menu: StepMenu | null) {
  if (!menu) return null
  const entry = listed.find(({ at }) => at === menu.index)
  if (!entry || JSON.stringify([entry.path.ids, menu.at]) !== menu.key) return null
  return stepActions(tools, { index: menu.index, at: menu.at, path: entry.path, name: entry.name, ways: menu.ways })
}

/** D106: the drawer's height and whether the pathways list shows, kept by the browser. */
function useDrawerLayout() {
  const [layout, setLayout] = useState(loadLayout)
  useEffect(() => {
    try {
      localStorage.setItem(LAYOUT, JSON.stringify(layout))
    } catch {
      // the browser keeps nothing; the drawer still works
    }
  }, [layout])
  return { layout, setLayout }
}

/** D106: the profile's zoom (null fits it to the drawer), the scrolling area it is drawn in and
 * Ctrl + wheel over it. */
function useProfileZoom(tab: DrawerTab, style: ReturnType<typeof styleOf>) {
  const [zoom, setZoom] = useState<number | null>(null)
  const mainRef = useRef<HTMLDivElement>(null)
  // The point of the figure to keep in place once the next zoom is drawn.
  const anchor = useRef<{ fx: number; fy: number; px: number; py: number } | null>(null)
  const wheelZoom = useRef<(event: WheelEvent) => void>(() => undefined)

  /** The zoom at which the figure fills the drawer. */
  const fitScale = () => {
    const el = mainRef.current
    if (!el) return 1
    return Math.min((el.clientWidth - 32) / style.width, (el.clientHeight - 16) / style.height)
  }
  /** Zoom keeping the point under `at` (the middle by default) where it is. */
  const zoomTo = (next: number, at?: { px: number; py: number }) => {
    const el = mainRef.current
    if (el) {
      const px = at?.px ?? el.clientWidth / 2
      const py = at?.py ?? el.clientHeight / 2
      anchor.current = {
        fx: (el.scrollLeft + px) / Math.max(1, el.scrollWidth),
        fy: (el.scrollTop + py) / Math.max(1, el.scrollHeight),
        px,
        py,
      }
    }
    setZoom(clampZoom(next))
  }
  const zoomIn = () => {
    const current = zoom ?? fitScale()
    zoomTo(ZOOMS.find((step) => step > current + 1e-6) ?? 4)
  }
  const zoomOut = () => {
    const current = zoom ?? fitScale()
    zoomTo([...ZOOMS].reverse().find((step) => step < current - 1e-6) ?? 0.5)
  }
  useLayoutEffect(() => {
    const el = mainRef.current
    const at = anchor.current
    anchor.current = null
    if (!el || !at || zoom === null) return
    el.scrollLeft = at.fx * el.scrollWidth - at.px
    el.scrollTop = at.fy * el.scrollHeight - at.py
  }, [zoom])
  // Ctrl + wheel zooms about the pointer, through a listener that may cancel the browser's zoom.
  useEffect(() => {
    wheelZoom.current = (event) => {
      const el = mainRef.current
      if (!el) return
      const box = el.getBoundingClientRect()
      const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15
      zoomTo((zoom ?? fitScale()) * factor, { px: event.clientX - box.left, py: event.clientY - box.top })
    }
  })
  useEffect(() => {
    const el = mainRef.current
    if (!el || tab !== 'profile') return
    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey && !event.metaKey) return
      event.preventDefault()
      wheelZoom.current(event)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [tab])

  return { zoom, setZoom, mainRef, zoomTo, zoomIn, zoomOut }
}
type Zoom = ReturnType<typeof useProfileZoom>

/** D190: the saved profiles (null while loading), which one is open and its pathways. */
function useOpenPathways(startId: string | null) {
  const [stored, setStored] = useState<EnergyProfile[] | null>(null)
  const [openId, setOpenId] = useState<string | null>(startId)
  const [paths, setPaths] = useState<Path[]>([])
  // D205: the open profile's own reference, shared by all its pathways; not the node cards'.
  const [profileRef, setProfileRef] = useState<string | null>(null)
  // Counts the profiles opened: opening one empties the choices, and it may hold the pathways
  // shown before (a copy), so they are asked for again.
  const [opened, setOpened] = useState(0)
  // The pathways as last drawn, for a pathway found after a render to be compared with.
  const pathsRef = useRef<Path[]>([])
  // The open profile for callbacks that finish after a render, such as a pathway being found.
  const openRef = useRef<string | null>(null)
  return {
    stored,
    setStored,
    openId,
    setOpenId,
    paths,
    setPaths,
    profileRef,
    setProfileRef,
    opened,
    setOpened,
    pathsRef,
    openRef,
  }
}
type OpenPathways = ReturnType<typeof useOpenPathways>

/** Changes to the pathways already in the profile: replace, remove and restore, and grow at
 * either end. */
function usePathEdits({ setPaths, openRef }: OpenPathways, setPicked: StepTools['setPicked'], setError: SetError) {
  const [notice, setNotice] = useState<Notice | null>(null)

  const replace = (index: number, next: Path | null) =>
    setPaths((current) => (next ? current.map((path, i) => (i === index ? next : path)) : current.filter((_, i) => i !== index)))

  /** D221: take a pathway out of the profile; Undo puts it back where it was. */
  const remove = (index: number, path: Path, text: string) => {
    setNotice({ text, undo: { path, at: index } })
    setPicked(null)
    replace(index, null)
  }
  const restore = (undo: { path: Path; at: number }) => {
    setPaths((current) => {
      // D344: another pathway may have been built since this one was removed.
      const building = undo.path.building && !current.some((path) => path.building)
      return [...current.slice(0, undo.at), { ...undo.path, building }, ...current.slice(undo.at)]
    })
    setPicked(null)
    setNotice(null)
  }

  /** Put the server's answer about `path`, asked for while the profile `asked` was open, into
   * the pathway at `index`; dropped when another profile is open by now or that place holds
   * another pathway. Only what the answer says changes, so a colour or tick changed meanwhile
   * stays. */
  const answered = (asked: string | null, index: number, path: Path, change: (now: Path) => Partial<Path>) => {
    if (openRef.current !== asked) return
    const key = JSON.stringify([path.ids, path.branchId])
    setPaths((current) =>
      current.map((now, i) => (i === index && JSON.stringify([now.ids, now.branchId]) === key ? { ...now, ...change(now) } : now)),
    )
  }

  /** Go on to `ids`; with `follow`, as far as one arrow leads on (D189). A step taken against
   * its arrow is one step: the walk only ever follows arrows (D228). */
  const extend = (index: number, path: Path, ids: string[], follow = true) => {
    const asked = openRef.current
    return api.extendPathway(ids, path.branchId, follow).then(
      (found) => answered(asked, index, path, () => answerOf(found)),
      (err: unknown) => setError(errorText(err)),
    )
  }

  /** Put `ids` before the first node; with `follow`, as far back as one arrow leads in. The
   * steps already there keep their moves along the axis (D194), counted from the new start. */
  const growBack = (index: number, path: Path, ids: string[], follow: boolean) => {
    const asked = openRef.current
    return api.extendPathway([...ids, ...path.ids], path.branchId, follow, true).then(
      (found) => {
        const added = found.path.length - path.ids.length
        answered(asked, index, path, (now) => ({
          ...answerOf(found),
          shifts: now.shifts.map((shift) => ({ ...shift, at: shift.at + added })),
        }))
      },
      (err: unknown) => setError(errorText(err)),
    )
  }
  /** D228: the same with one node, or none: the pathway as it is. */
  const extendBack = (index: number, path: Path, id: string | null, follow = true) =>
    growBack(index, path, id ? [id] : [], follow)

  /** D344: build the pathway at `index` on the canvas, or stop building it. */
  const build = (index: number, on: boolean) => setPaths((current) => buildingOnly(current, on ? index : undefined))

  return { notice, setNotice, replace, remove, restore, extend, extendBack, growBack, build }
}
type PathEdits = ReturnType<typeof usePathEdits>

/** D314: the step whose panel the list area shows, and which of its actions has its choices
 * listed (Continue with, Start before, Swap for). */
function useStepSelection(setLayout: SetLayout) {
  // It stays on the node while the pathway changes under it (A228); `findStep` finds it again.
  const [picked, setPicked] = useState<Picked | null>(null)
  const [openAction, setOpenAction] = useState<string | null>(null)

  /** Choose the step, so the list area shows its panel. */
  const choose = (index: number, at: number, path: Path) => {
    setPicked({ index, at, id: path.ids[at] })
    setOpenAction(null)
    setLayout((current) => (current.pathways ? current : { ...current, pathways: true }))
  }

  return { picked, setPicked, openAction, setOpenAction, choose }
}
type StepSelection = ReturnType<typeof useStepSelection>

/** D228, D314: the menu of one step of a pathway, below its name or at the pointer. */
function useStepMenu() {
  const [stepMenu, setStepMenu] = useState<StepMenu | null>(null)

  /** Open the menu of the step at `at` of a pathway at (x, y), and ask what it can do. */
  const openStepAt = (x: number, y: number, index: number, at: number, path: Path) => {
    const key = JSON.stringify([path.ids, at])
    setStepMenu({ x, y, index, at, key, ways: null })
    loadWays(path, at).then((ways) =>
      setStepMenu((menu) => (menu && menu.index === index && menu.key === key ? { ...menu, ways } : menu)),
    )
  }
  /** Below the step's name in the list. */
  const openStep = (element: HTMLElement, index: number, at: number, path: Path) => {
    const box = element.getBoundingClientRect()
    openStepAt(box.left, box.bottom + 2, index, at, path)
  }

  return { stepMenu, setStepMenu, openStepAt, openStep }
}
type StepMenuControls = ReturnType<typeof useStepMenu>

/** Tells the app which pathways and reference are drawn and which tab and profile are open, and
 * makes an adopted reference the profile's own. */
function useDrawerReports({
  openId,
  setProfileRef,
  kept,
  reference,
  livePaths,
  tab,
  onPathsChange,
  onViewChange,
}: {
  openId: string | null
  setProfileRef: OpenPathways['setProfileRef']
  kept: string | null
  reference: string | null
  livePaths: Path[]
  tab: DrawerTab
  onPathsChange?: (paths: DrawerPath[], referenceId: string | null) => void
  onViewChange?: (view: DrawerView) => void
}) {
  useEffect(() => {
    if (openId && !kept && reference) setProfileRef(reference)
  }, [openId, kept, reference, setProfileRef])

  const pathsKey = JSON.stringify({
    paths: livePaths.map((path) => ({ ids: path.ids, branch_id: path.branchId, shifts: path.shifts, colour: path.colour })),
    reference,
  })
  useEffect(() => {
    const shown = JSON.parse(pathsKey) as { paths: DrawerPath[]; reference: string | null }
    onPathsChange?.(shown.paths, shown.reference)
  }, [pathsKey, onPathsChange])

  const viewKey = JSON.stringify({ tab, profile_id: openId })
  useEffect(() => {
    onViewChange?.(JSON.parse(viewKey) as DrawerView)
  }, [viewKey, onViewChange])
}

/** The open profile's pathways as they are drawn now, the chosen step among them and the node
 * they are relative to; the app is told of what is drawn. */
function useDrawnPathways({
  canvas,
  pathways,
  picked,
  referenceId,
  style,
  tab,
  onPathsChange,
  onViewChange,
}: {
  canvas: Canvas
  pathways: OpenPathways
  picked: Picked | null
  referenceId: string | null
  style: ReturnType<typeof styleOf>
  tab: DrawerTab
  onPathsChange?: (paths: DrawerPath[], referenceId: string | null) => void
  onViewChange?: (view: DrawerView) => void
}) {
  const { openId, paths, profileRef, setProfileRef, pathsRef } = pathways
  const labels = useMemo(() => pathwayLabels(canvas), [canvas])
  const branches = useMemo(() => new Map(canvas.branches.map((branch) => [branch.id, branch])), [canvas.branches])
  pathsRef.current = paths

  const shown = describePathways(canvas, branches, labels, paths, style)
  const { livePaths, onPaths } = shown
  const chosenStep = findStep(shown.listed, picked)
  // D205: the profile's reference while it is on a pathway in it; one on a hidden pathway is
  // kept for when that is shown again.
  const keptReference = profileRef && paths.some((path) => path.ids.includes(profileRef)) ? profileRef : null
  const reference = profileReference(keptReference, referenceId, onPaths, livePaths)
  useDrawerReports({
    openId,
    setProfileRef,
    kept: keptReference,
    reference,
    livePaths,
    tab,
    onPathsChange,
    onViewChange,
  })
  return { labels, branches, shown, chosenStep, keptReference, reference }
}

/** A figure Claude asked for (D226) and an export asked from the palette (D330); each waits
 * here until the profile's numbers are in. */
function useAskedOutputs() {
  const [figureAsked, setFigureAsked] = useState<'svg' | 'png' | null>(null)
  const [exportAsked, setExportAsked] = useState<{ format: string } | null>(null)
  return { figureAsked, setFigureAsked, exportAsked, setExportAsked }
}
type AskedOutputs = ReturnType<typeof useAskedOutputs>

/** The computed profile and energy table of exactly what is asked for now. */
function useProfileNumbers({
  request,
  refreshKey,
  wanted,
  setError,
}: {
  request: ProfileRequest | null
  refreshKey: number
  /** Whether anything needs the numbers: the open drawer, or a figure asked for. */
  wanted: boolean
  setError: SetError
}) {
  const [result, setResult] = useState<Result | null>(null)
  const requestKey = JSON.stringify(request)
  // The refresh belongs to the result too: changed records invalidate old numbers.
  const resultKey = JSON.stringify([requestKey, refreshKey])
  const currentResultKey = useRef(resultKey)
  currentResultKey.current = resultKey

  useEffect(() => {
    const request = JSON.parse(requestKey) as ProfileRequest | null
    if (!request || !wanted) return
    let current = true
    Promise.all([api.profiles(request), api.energyTable(request)]).then(
      ([profiles, table]) => {
        if (!current) return
        setResult({ key: resultKey, request: requestKey, profiles, table })
        // A fetch that succeeds clears an earlier drawer error (a failed save, export or
        // "Continue with"), so it does not stay on screen for good.
        setError(null)
      },
      (err: unknown) => current && setResult({ key: resultKey, request: requestKey, error: errorText(err) }),
    )
    return () => {
      current = false
    }
  }, [requestKey, resultKey, wanted, setError])

  // A result for another request (type, level, reference, pathways, BSSE) is never drawn.
  // While the same request is only being fetched again after a record changed (refreshKey),
  // the last result stays up rather than flashing "Loading…" on every edit; exports wait for
  // the refreshed numbers.
  const shownResult = request && result?.request === requestKey ? result : null
  const fresh = shownResult !== null && result?.key === resultKey
  const shownProfiles = shownResult?.profiles ?? null
  const shownTable = shownResult?.table ?? null
  return {
    request,
    resultKey,
    currentResultKey,
    setResult,
    shownResult,
    fresh,
    shownProfiles,
    shownTable,
    exportProfiles: fresh ? shownProfiles : null,
    exportTable: fresh ? shownTable : null,
  }
}
type ProfileNumbers = ReturnType<typeof useProfileNumbers>

/** D189: asks for the ways on from each pathway's end again whenever its nodes or the canvas
 * change, so a step undone or an edge drawn later never leaves a pathway at a dead end. Returns
 * a key of the canvas's arrows, groups and nodes. */
function useWaysOn(canvas: Canvas, { paths, setPaths, opened }: OpenPathways, refreshKey: number, open: boolean) {
  const graphKey = useMemo(
    () =>
      JSON.stringify([
        canvas.transitions.map((transition) => [transition.source_id, transition.target_id]),
        canvas.groups.map((group) => [group.id, group.label, group.member_ids, group.representative_id, group.outgoing_branch_id]),
        canvas.nodes.map((node) => [node.id, node.label, node.branch_id]),
      ]),
    [canvas],
  )
  const endsKey = JSON.stringify(paths.map((path) => [path.ids, path.branchId]))
  useEffect(() => {
    if (!open) return
    const ends = JSON.parse(endsKey) as [string[], string | null][]
    let current = true
    for (const [ids, branchId] of ends) {
      if (!ids.length) continue
      const offer = ({ choices, before, transitions }: Pick<Path, 'choices' | 'before' | 'transitions'>) => {
        if (!current) return
        const ways = JSON.stringify([choices, before, transitions])
        setPaths((now) =>
          now.map((path) =>
            path.branchId === branchId &&
            JSON.stringify(path.ids) === JSON.stringify(ids) &&
            JSON.stringify([path.choices, path.before, path.transitions]) !== ways
              ? { ...path, choices, before, transitions }
              : path,
          ),
        )
      }
      api.extendPathway(ids, branchId, false).then(
        (found) => offer(answerOf(found)),
        // The server refuses a pathway with a gap (a deleted arrow or node): its old ways and
        // marked arrows go. A network failure says nothing about them, so they stay.
        (err: unknown) => {
          if (err instanceof ApiError && err.status < 500) offer({ choices: [], before: [], transitions: [] })
        },
      )
    }
    return () => {
      current = false
    }
  }, [endsKey, graphKey, refreshKey, open, opened, setPaths])
  return graphKey
}

/** D344: the energy each way's node will have on the profile once taken, by `candidateKey`: the
 * server values each listed pathway with one way added as the profile would be after that click
 * (A247). Empty while there is nothing to say, or when the server refuses. */
function useWayEnergies({
  request,
  listed,
  labels,
  settings,
  refreshKey,
  open,
}: {
  request: ProfileRequest | null
  listed: NamedPath[]
  labels: Map<string, string>
  settings: Settings | null
  refreshKey: number
  open: boolean
}): Map<string, WayEnergy> {
  const drawn = listed.filter(({ path }) => path.shown)
  const candidates = listed.flatMap((entry) =>
    offeredWays(entry.path).map((way) => ({
      ...way,
      replaces: drawn.includes(entry) ? drawn.indexOf(entry) : null,
      follow: way.side,
      branch_id: entry.path.branchId,
    })),
  )
  const reference = request?.reference_id
  const onSomePath =
    !!reference && [...(request?.paths ?? []), ...candidates.map((way) => way.candidate)].some((ids) => ids.includes(reference))
  const askedKey = JSON.stringify(onSomePath && candidates.length ? { request, candidates } : null)
  const [result, setResult] = useState<{ key: string; points: Map<string, ProfilePoint>; type: string } | null>(null)

  useEffect(() => {
    type Candidate = Offered & Omit<ProfileCandidate, 'path'>
    const asked = JSON.parse(askedKey) as { request: ProfileRequest; candidates: Candidate[] } | null
    if (!asked || !open) return
    let current = true
    const candidates = asked.candidates.map(({ candidate, replaces, follow, branch_id }) => ({
      path: candidate,
      replaces,
      follow,
      branch_id,
    }))
    api.profiles({ ...asked.request, candidates }).then(
      (data) => current && setResult({ key: askedKey, type: data.type, points: wayPoints(data, asked.candidates) }),
      () => current && setResult(null),
    )
    return () => {
      current = false
    }
  }, [askedKey, refreshKey, open])

  return useMemo(() => {
    // Numbers asked for something else are never shown.
    if (result?.key !== askedKey) return new Map<string, WayEnergy>()
    const name = (reference && labels.get(reference)) || 'the reference'
    return new Map([...result.points].map(([key, point]) => [key, wayEnergy(point, result.type, name, settings)]))
  }, [result, askedKey, reference, labels, settings])
}

/** D344: what the canvas is to mark: the pathway being built with the ways on and in it offers,
 * and the node pointed at. */
function canvasBuildOf(
  { listed, swatchOf }: Pathways,
  labels: Map<string, string>,
  energies: Map<string, WayEnergy>,
  pointed: string | null,
): CanvasBuild | null {
  // A button can go without the pointer leaving it, so a node no pathway offers is forgotten.
  const offered = pointed !== null && listed.some(({ path }) => offeredWays(path).some((way) => way.id === pointed))
  const pointedAt = offered ? pointed : null
  const entry = listed.find(({ path }) => path.building)
  if (!entry) return pointedAt ? { pathway: null, pointedAt } : null
  const { path, name, colour, at } = entry
  const ways = offeredWays(path).map((way) => {
    const place = way.side === 'after' ? 'as the next step' : 'before the first step'
    const said = `Add ${labels.get(way.id) ?? way.label} ${place} of “${name}”.`
    const energy = energies.get(candidateKey(way))
    return { side: way.side, id: way.id, label: way.label, title: energy ? `${said} ${energy.title}` : said }
  })
  return { pathway: { colour: swatchOf(at, colour, path), ids: path.ids, transitions: path.transitions, ways }, pointedAt }
}

/** D344: tells the app what to mark on the canvas, nothing while the drawer is closed. Returns
 * what the ways' buttons call to point at a node. */
function useBuildReport({
  shown,
  labels,
  energies,
  open,
  onBuildChange,
}: {
  shown: Pathways
  labels: Map<string, string>
  energies: Map<string, WayEnergy>
  open: boolean
  onBuildChange?: (build: CanvasBuild | null) => void
}) {
  const [pointed, setPointed] = useState<string | null>(null)
  const buildKey = JSON.stringify(open ? canvasBuildOf(shown, labels, energies, pointed) : null)
  useEffect(() => {
    onBuildChange?.(JSON.parse(buildKey) as CanvasBuild | null)
  }, [buildKey, onBuildChange])
  useEffect(() => () => onBuildChange?.(null), [onBuildChange])
  return setPointed
}

/** D314: keeps the chosen step's panel in order: Escape closes it, a step that is gone is
 * forgotten, and what the step can do is asked for. Returns that, null until it is known. */
function useStepWays(selection: StepSelection, step: ChosenStep | null, graphKey: string, open: boolean) {
  const { picked, setPicked } = selection
  // What the chosen step's panel can offer, for the pathway and step it was asked for (`key`).
  const [panelWays, setPanelWays] = useState<{ key: string; ways: StepWays } | null>(null)
  const stepKey = step ? JSON.stringify([step.entry.at, step.entry.path.ids, step.at]) : null

  // Escape goes back to the list, unless something else took it (a menu, a field).
  const panelOpen = step !== null
  useEffect(() => {
    if (!panelOpen) return
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement
      if (event.key !== 'Escape' || event.defaultPrevented || /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return
      setPicked(null)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [panelOpen, setPicked])
  // The chosen step is forgotten once it is gone (A228).
  const gone = picked !== null && step === null
  useEffect(() => {
    if (gone) setPicked(null)
  }, [gone, setPicked])
  // Asked for again whenever the step, its pathway's nodes or the canvas change.
  useEffect(() => {
    if (!open || !step || !stepKey) return
    let current = true
    loadWays(step.entry.path, step.at).then((ways) => current && setPanelWays({ key: stepKey, ways }))
    return () => {
      current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `stepKey` names the step and its pathway
  }, [stepKey, graphKey, open])

  return panelWays?.key === stepKey ? panelWays.ways : null
}

/** Saves every change to the open profile's pathways (and its reference) at once, one save
 * after the other, so leaving the drawer or the app loses nothing. */
function useAutosave({
  pathways,
  keptReference,
  lastSaved,
  saving,
  inInvestigation,
  setError,
}: {
  pathways: OpenPathways
  keptReference: string | null
  /** What the open profile last saved. */
  lastSaved: RefObject<string | null>
  /** The last save, create or delete sent. */
  saving: RefObject<Promise<unknown>>
  inInvestigation: ReturnType<typeof captureInvestigation>
  setError: SetError
}) {
  const { openId, paths, setStored } = pathways
  const storedKey = JSON.stringify({ paths: storedOf(paths), reference_id: keptReference })
  useEffect(() => {
    if (!openId || lastSaved.current === null || lastSaved.current === storedKey) return
    type Stored = { paths: ProfilePath[]; reference_id: string | null }
    const before = JSON.parse(lastSaved.current) as Stored
    lastSaved.current = storedKey
    const whole = JSON.parse(storedKey) as Stored
    // Only what changed here is sent: the reference the drawer adopts for a profile without one
    // must not send its pathways too, which would undo a change Claude made meanwhile.
    const body: Partial<Stored> = {}
    if (JSON.stringify(before.paths) !== JSON.stringify(whole.paths)) body.paths = whole.paths
    if (before.reference_id !== whole.reference_id) body.reference_id = whole.reference_id
    // The kept copy takes the change at once, not when the save comes back: a profile opened
    // again before then must open as it was left, not as it was last saved.
    // D221: its pathways that lost a node are among `body.paths` from now on, when sent.
    const lost = body.paths ? { lost: [] } : {}
    setStored((current) => current?.map((profile) => (profile.id === openId ? { ...profile, ...body, ...lost } : profile)) ?? null)
    saving.current = saving.current
      .then(() => inInvestigation(() => api.updateEnergyProfile(openId, body)))
      .then(
        () => undefined,
        (err: unknown) => setError(errorText(err)),
      )
    // `inInvestigation` is the same function on every render (held in a ref), so it never re-runs this.
  }, [openId, storedKey, inInvestigation, setStored, setError, lastSaved, saving])
}

/** D190: loads the saved profiles, opens them, has every change to the open one saved, and creates,
 * renames, duplicates and deletes them. */
function useSavedProfiles({
  pathways,
  saved,
  resumeBuild,
  onResumed,
  keptReference,
  onShow,
  setError,
}: {
  pathways: OpenPathways
  saved: DrawerView | undefined
  resumeBuild?: string[]
  onResumed?: () => void
  /** D205: the profile's reference while it is on one of its pathways. */
  keptReference: string | null
  /** Forgets what belonged to the profile open before. */
  onShow: () => void
  setError: SetError
}) {
  const { stored, setStored, openId, setOpenId, setPaths, setProfileRef, setOpened, pathsRef, openRef } = pathways
  const [renaming, setRenaming] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  // What the open profile last saved, so a change is saved once and loading saves nothing.
  const lastSaved = useRef<string | null>(null)
  // The last save, create or delete sent: each waits for the one before it.
  const saving = useRef<Promise<unknown>>(Promise.resolve())
  const inInvestigation = useRef(captureInvestigation()).current

  // Read once each time the drawer opens; the remembered one opens, else the first. Before the
  // view is restored (no `saved`) none opens: this drawer is about to be replaced, and naming a
  // profile now could undo what is being restored.
  // A pathway added meanwhile waits for them (`addPath`); settled either way.
  const loading = useRef<Promise<unknown>>(Promise.resolve())
  useEffect(() => {
    let current = true
    loading.current = api.energyProfiles().then(
      (found) => {
        if (!current) return
        const open = saved ? (found.find((profile) => profile.id === saved.profile_id) ?? found[0]) : undefined
        setStored(found)
        show(open, open?.id === saved?.profile_id ? resumeBuild : undefined)
        onResumed?.()
      },
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, from what the drawer started with
  }, [])

  /** Open a saved profile (none: no profile); the pathway through `building` is built at once. */
  const show = (profile: EnergyProfile | undefined, building?: string[]) => {
    const found = pathsOf(profile)
    const at = found.findIndex((path) => JSON.stringify(path.ids) === JSON.stringify(building))
    const next = at < 0 ? found : buildingOnly(found, at)
    const reference = profile?.reference_id ?? null
    lastSaved.current = profile ? JSON.stringify({ paths: storedOf(next), reference_id: reference }) : null
    openRef.current = profile?.id ?? null
    pathsRef.current = next // a pathway added before the next render is compared with these
    setOpenId(profile?.id ?? null)
    setPaths(next)
    setOpened((count) => count + 1)
    setProfileRef(reference)
    setRenaming(null)
    onShow()
  }

  useAutosave({ pathways, keptReference, lastSaved, saving, inInvestigation, setError })

  // A profile being made (New, or the first pathway with none open): a pathway found
  // meanwhile joins it, not the profile open before it, which it is about to replace.
  const creating = useRef<Promise<unknown> | null>(null)
  /** A new, empty profile, opened; made after any save still on its way. */
  const newProfile = (): Promise<EnergyProfile> => {
    const made = saving.current
      .then(() => inInvestigation(() => api.createEnergyProfile({})))
      .then((created) => {
        setStored((current) => [...(current ?? []), created])
        show(created)
        return created
      })
    saving.current = made.catch(() => undefined)
    creating.current = made
    const done = () => {
      if (creating.current === made) creating.current = null
    }
    made.then(done, done)
    return made
  }

  const openProfile = stored?.find((profile) => profile.id === openId)
  const rename = (name: string) => {
    if (!openProfile) return
    if (name.trim() === openProfile.name) return setRenaming(null)
    api.updateEnergyProfile(openProfile.id, { name }).then(
      (updated) => {
        setStored((current) => current?.map((profile) => (profile.id === updated.id ? { ...profile, name: updated.name } : profile)) ?? null)
        setRenaming(null)
        setError(null)
      },
      (err: unknown) => setError(errorText(err)),
    )
  }
  const duplicateProfile = () => {
    if (!openProfile) return
    // The copy is made from what was saved last, after any save still on its way.
    saving.current = saving.current.then(() =>
      inInvestigation(() => api.duplicateEnergyProfile(openProfile.id)).then(
        (copy) => {
          setStored((current) => [...(current ?? []), copy])
          show(copy)
        },
        (err: unknown) => setError(errorText(err)),
      ),
    )
  }
  /** Deletes the open profile after any save still on its way; a refusal reaches the caller. */
  const deleteProfile = () => {
    const gone = openProfile!.id
    const deleted = saving.current.then(() => inInvestigation(() => api.deleteEnergyProfile(gone)))
    saving.current = deleted.then(
      () => {
        const rest = (stored ?? []).filter((profile) => profile.id !== gone)
        setStored(rest)
        show(rest[0])
      },
      () => undefined,
    )
    return deleted
  }

  return {
    loading,
    creating,
    show,
    newProfile,
    openProfile,
    renaming,
    setRenaming,
    rename,
    duplicateProfile,
    deleting,
    setDeleting,
    deleteProfile,
  }
}
type SavedProfiles = ReturnType<typeof useSavedProfiles>

/** The ways a new pathway comes into the profile: from a node, from a branch, or off a step of
 * another pathway. */
function useNewPathways({
  canvas,
  branches,
  labels,
  selectedId,
  pathways,
  profiles,
  edits,
  setError,
}: {
  canvas: Canvas
  branches: Map<string, Branch>
  labels: Map<string, string>
  selectedId: string | null
  pathways: OpenPathways
  profiles: SavedProfiles
  edits: PathEdits
  setError: SetError
}) {
  const { setPaths, pathsRef, openRef } = pathways
  const { loading, creating, newProfile } = profiles
  const { setNotice, extend, extendBack } = edits

  /** Add a pathway to the open profile, or to the one being made; "Profile 1" is made first
   * when none is open, and two pathways added at once share the one profile made for them.
   * Before the saved profiles are in, it waits for them: it joins the one that opens then. */
  const addPath = (path: Path) => {
    void loading.current.then(() => {
      if (!openRef.current && !creating.current) void newProfile().catch(() => undefined)
      // A profile being made is empty, and `pathsRef` still holds the one open before it.
      const made = creating.current !== null
      const ready = creating.current ?? Promise.resolve()
      ready.then(
        () => {
          // D221: the same nodes in the same order would be drawn on top of the pathway already
          // there; that one is shown instead, and the list says so.
          const key = JSON.stringify(path.ids)
          const same = made ? -1 : pathsRef.current.findIndex((other) => JSON.stringify(other.ids) === key)
          if (same < 0) {
            setNotice(null)
            return setPaths((current) => withPathway(current, path))
          }
          const { name } = pathwayLegend(canvas, branches, labels, path.ids, pathsRef.current[same].branchId, same)
          setNotice({ text: `“${name}” is already in this profile.` })
          setPaths((current) => shownAgain(current, path.ids, path.building))
        },
        (err: unknown) => setError(errorText(err)),
      )
    })
  }

  const startAtSelection = () => {
    if (!selectedId) return
    api.extendPathway([selectedId]).then(
      // D344: a pathway started from a node is built on the canvas at once.
      (found) => addPath({ ...newPath(found, null), building: true }),
      (err: unknown) => setError(errorText(err)),
    )
  }

  const addBranch = (branchId: string) =>
    api.branchPathway(branchId).then(
      (found) => addPath(newPath(found, branchId)),
      (err: unknown) => setError(errorText(err)),
    )

  /** D314: the step at `at` of a pathway takes `choice` as the way on. On the last step the
   * pathway grows; on any other a new pathway is made, the steps up to this one and the way
   * taken, walked on while one arrow leads (never against an arrow). */
  const continueWith = (index: number, path: Path, at: number, choice: Choice) => {
    const follow = !choice.against
    if (at === path.ids.length - 1) return extend(index, path, [...path.ids, choice.node_id], follow)
    const asked = openRef.current
    return api.extendPathway([...path.ids.slice(0, at + 1), choice.node_id], path.branchId, follow).then(
      (found) => {
        // It is a way on from a pathway of the profile it was asked in, not of another one.
        if (openRef.current !== asked) return
        addPath(newPath(found, null, path.shifts.filter((shift) => shift.at <= at)))
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  /** D314: the step at `at` takes `choice` as the way in (none: as far back as the arrows lead).
   * On the first step the pathway grows; on any other a new pathway is made, the way taken and
   * the steps from this one, walked back while one arrow leads in. */
  const startBefore = (index: number, path: Path, at: number, choice: Choice | null) => {
    const follow = !choice?.against
    if (at === 0) return extendBack(index, path, choice?.node_id ?? null, follow)
    const suffix = path.ids.slice(at)
    const asked = openRef.current
    return api.extendPathway(choice ? [choice.node_id, ...suffix] : suffix, path.branchId, follow, true).then(
      (found) => {
        if (openRef.current !== asked) return
        const added = found.path.length - suffix.length
        const shifts = path.shifts
          .filter((shift) => shift.at >= at)
          .map((shift) => ({ ...shift, at: shift.at - at + added }))
        addPath(newPath(found, null, shifts))
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  return { addPath, startAtSelection, addBranch, continueWith, startBefore }
}
type NewPathways = ReturnType<typeof useNewPathways>

/** What the rest of the app asks of the drawer: start a pathway, make a figure, export, or (D314)
 * add a node to a profile's pathway. */
function useDrawerRequests({
  asked,
  pathways,
  profiles,
  edits,
  startAtSelection,
  outputs,
  setError,
}: {
  asked: Request | null | undefined
  pathways: OpenPathways
  profiles: SavedProfiles
  edits: PathEdits
  startAtSelection: () => void
  outputs: AskedOutputs
  setError: SetError
}) {
  const { stored, openId, paths, openRef } = pathways
  const { setFigureAsked, setExportAsked } = outputs
  // "Add to energy profile" from the canvas, as `place:<after|before>:<pathway>:<node>:
  // <profile>`; kept until the profile is open, since the drawer may only just have opened.
  const [placeAsked, setPlaceAsked] = useState<string[] | null>(null)
  useRequest(asked, 'drawer', (action) => {
    if (action.startsWith('place:')) setPlaceAsked(action.split(':').slice(1))
    else if (action.startsWith('build:')) buildStep(action.split(':').slice(1))
    else if (action === 'start') startAtSelection()
    else if (action === 'figure:svg' || action === 'figure:png') setFigureAsked(action === 'figure:svg' ? 'svg' : 'png')
    else if (action.startsWith('export:')) setExportAsked({ format: action.slice('export:'.length) })
  })

  /** D344: "+ Next" or "+ Before" on the canvas: takes that way on the pathway being built, as
   * its "Continue with" or "Start before" button does; nothing once it is no longer offered. */
  const buildStep = ([side, id]: string[]) => {
    const index = paths.findIndex((path) => path.building)
    const path = paths[index]
    if (!path || !offeredWays(path).some((way) => way.side === side && way.id === id)) return
    return side === 'after' ? edits.extend(index, path, [...path.ids, id]) : edits.extendBack(index, path, id)
  }

  /** Adds the node to the open profile's pathway at `index`, after its last step or before its
   * first. */
  const placeNode = (side: string, index: number, nodeId: string, profileId: string) => {
    const path = paths[index]
    if (!path) return setError('That pathway is no longer in the profile')
    // Asked again for the pathway as it is now: it may have changed since the menu opened.
    const place = (found: PathPlacement[]) => {
      if (openRef.current !== profileId) return
      const ids = side === 'after' ? found[0]?.after : found[0]?.before
      if (!ids) return setError(found[0]?.why ?? 'It no longer fits there')
      // After: the ways on are listed again (follow off); before: grown back, the moves kept.
      return side === 'after'
        ? edits.extend(index, path, [...path.ids, ...ids], false)
        : edits.growBack(index, path, ids, false)
    }
    api
      .pathwayPlacements([{ path: path.ids, branch_id: path.branchId }], nodeId)
      .then(place, (err: unknown) => setError(errorText(err)))
  }

  useEffect(() => {
    if (!placeAsked || stored === null) return
    const [side, index, nodeId, profileId] = placeAsked
    if (openId !== profileId) {
      const wanted = stored.find((profile) => profile.id === profileId)
      if (wanted) return profiles.show(wanted) // the request is kept: it runs once this profile is open
      setError('The profile to add to is no longer there')
    } else placeNode(side, Number(index), nodeId, profileId)
    setPlaceAsked(null)
  }, [placeAsked, stored, openId, paths]) // eslint-disable-line react-hooks/exhaustive-deps -- `show` and `extend` only set state
}

/** Everything that changes which pathways the drawer holds: the saved profiles, new pathways and
 * what the rest of the app asks for. */
function useProfileChanges({
  canvas,
  branches,
  labels,
  selectedId,
  saved,
  resumeBuild,
  onResumed,
  asked,
  pathways,
  keptReference,
  selection,
  menu,
  edits,
  outputs,
  setError,
}: {
  canvas: Canvas
  branches: Map<string, Branch>
  labels: Map<string, string>
  selectedId: string | null
  saved: DrawerView | undefined
  resumeBuild: string[] | undefined
  onResumed: (() => void) | undefined
  asked: Request | null | undefined
  pathways: OpenPathways
  keptReference: string | null
  selection: StepSelection
  menu: StepMenuControls
  edits: PathEdits
  outputs: AskedOutputs
  setError: SetError
}) {
  const profiles = useSavedProfiles({
    pathways,
    saved,
    resumeBuild,
    onResumed,
    keptReference,
    onShow: () => {
      selection.setPicked(null)
      menu.setStepMenu(null)
      edits.setNotice(null)
    },
    setError,
  })
  const additions = useNewPathways({ canvas, branches, labels, selectedId, pathways, profiles, edits, setError })
  const { startAtSelection } = additions
  useDrawerRequests({ asked, pathways, profiles, edits, startAtSelection, outputs, setError })
  return { profiles, additions }
}

/** Gathers what a step's actions work with. */
function stepToolsOf({
  canvas,
  labels,
  edits,
  selection,
  additions,
}: {
  canvas: Canvas
  labels: Map<string, string>
  edits: PathEdits
  selection: StepSelection
  additions: NewPathways
}): StepTools {
  return {
    canvas,
    labels,
    replace: edits.replace,
    setPicked: selection.setPicked,
    choose: selection.choose,
    addPath: additions.addPath,
    continueWith: additions.continueWith,
    startBefore: additions.startBefore,
  }
}

/** The profile as PNG or SVG and the table as CSV: from the Export menu, or once the numbers are
 * in for an export asked from the palette or a figure Claude asked for. */
function useExports({
  numbers,
  shown,
  settings,
  style,
  loaded,
  profileName,
  investigationName,
  outputs,
  onFigure,
  setError,
}: {
  numbers: ProfileNumbers
  shown: Pathways
  settings: Settings | null
  style: ReturnType<typeof styleOf>
  /** Whether the saved profiles are in. */
  loaded: boolean
  profileName: string | undefined
  investigationName: string
  outputs: AskedOutputs
  onFigure?: (figure: { name: string; blob: Blob } | { error: string }) => void
  setError: SetError
}) {
  const { request, resultKey, currentResultKey, setResult, shownResult, fresh, exportProfiles, exportTable } = numbers
  const { figureAsked, setFigureAsked, exportAsked, setExportAsked } = outputs
  // A render can come between the export and its state being cleared, and must not export again.
  const exported = useRef<object | null>(null)

  // D181: the saved figure is drawn afresh in the style alone, without the screen's text scale,
  // zoom or pointer marks.
  const drawFigure = () => exportProfiles && figureOf({ data: exportProfiles, ...shown.series, settings })

  const exportSvg = () => {
    const svg = drawFigure()
    if (svg) saveProfileSvg(svg)
  }

  /** Why nothing can be made of the profile (`verb`: draw, export), null when it can, or
   * undefined while its numbers are still being worked out. */
  const refusalTo = (verb: string) => {
    if (!shown.drawn.length) return `The open profile shows no pathway, so there is nothing to ${verb}`
    if (!request) return `There are no energies to ${verb} yet`
    if (!fresh) return undefined
    return shownResult?.error ?? null
  }

  // D226: the figure Claude asked for.
  useEffect(() => {
    if (!figureAsked || !loaded) return
    const refusal = refusalTo('draw')
    if (refusal === undefined) return
    // After this render: drawing the figure renders it off screen (figureOf).
    const timer = setTimeout(() => {
      setFigureAsked(null)
      const svg = refusal ? null : drawFigure()
      if (!svg) return onFigure?.({ error: refusal || 'Could not draw the profile' })
      const name = `${fileName(`energy-profile ${profileName ?? ''}`.trim(), 'energy-profile')}.${figureAsked}`
      const made = figureAsked === 'svg' ? Promise.resolve(profileSvgBlob(svg)) : profilePngBlob(svg, style)
      made.then(
        (blob) => onFigure?.({ name, blob }),
        (err: unknown) => onFigure?.({ error: errorText(err) }),
      )
    }, 0)
    return () => clearTimeout(timer)
  })

  const exportPng = () => {
    const svg = drawFigure()
    if (svg) saveProfilePng(svg, style, () => setError('Could not export the profile image'))
  }

  const exportCsv = () => {
    if (!request || !exportTable) return
    const key = resultKey
    api.energyTableCsv(request).then(
      (blob) => {
        const name = fileName(`energy-table ${investigationName} ${profileName ?? ''}`.trim(), 'energy-table')
        if (currentResultKey.current === key) downloadBlob(blob, `${name}.csv`)
      },
      (err: unknown) => {
        if (currentResultKey.current !== key) return
        setResult((previous) => previous?.key === key ? { ...previous, error: errorText(err) } : previous)
      },
    )
  }

  // D330: an export asked from the palette.
  useEffect(() => {
    if (!exportAsked || !loaded) return
    const refusal = refusalTo('export')
    if (refusal === undefined) return
    // After this render, as the figure above.
    const timer = setTimeout(() => {
      if (exported.current === exportAsked) return
      exported.current = exportAsked
      setExportAsked(null)
      if (refusal) setError(refusal)
      else if (exportAsked.format === 'csv') exportCsv()
      else if (exportAsked.format === 'svg') exportSvg()
      else exportPng()
    }, 0)
    return () => clearTimeout(timer)
  })

  return { exportSvg, exportPng, exportCsv }
}
type Exports = ReturnType<typeof useExports>

/** The strip at the drawer's top edge that is dragged, or moved with ↑ and ↓, to set its height. */
function DrawerResizeHandle({ height, setLayout }: { height: number; setLayout: SetLayout }) {
  const resizing = useRef<{ y: number; height: number } | null>(null)
  return (
    <div
      className="drawer-resize"
      role="separator"
      aria-orientation="horizontal"
      aria-label="Drawer height"
      title="Drag to make the drawer taller or shorter"
      tabIndex={0}
      onPointerDown={(event) => {
        resizing.current = { y: event.clientY, height: drawerHeight(height) }
        event.currentTarget.setPointerCapture(event.pointerId)
      }}
      onPointerMove={(event) => {
        const start = resizing.current
        if (start) setLayout((current) => ({ ...current, height: drawerHeight(start.height + start.y - event.clientY) }))
      }}
      onPointerUp={() => (resizing.current = null)}
      onKeyDown={(event) => {
        const step = event.key === 'ArrowUp' ? 40 : event.key === 'ArrowDown' ? -40 : 0
        if (step) setLayout((current) => ({ ...current, height: drawerHeight(drawerHeight(current.height) + step) }))
      }}
    />
  )
}

/** The zoom buttons of the profile. */
function ZoomControls({ zoom, disabled }: { zoom: Zoom; disabled: boolean }) {
  return (
    // D181: one group: out, the level (Fit, or the zoom, which goes back to Fit), in.
    <div className="zoom" role="group" aria-label="Zoom">
      <button
        className="small"
        onClick={zoom.zoomOut}
        disabled={disabled}
        aria-label="Zoom out"
        title="Zoom out (Ctrl + wheel)"
      >
        −
      </button>
      <button
        className="small zoom-level"
        onClick={() => (zoom.zoom === null ? zoom.zoomTo(1) : zoom.setZoom(null))}
        disabled={disabled}
        title={zoom.zoom === null ? 'Fitted to the drawer; click for 100 %' : 'Fit the profile to the drawer'}
      >
        {zoom.zoom === null ? 'Fit' : `${Math.round(zoom.zoom * 100)} %`}
      </button>
      <button
        className="small"
        onClick={zoom.zoomIn}
        disabled={disabled}
        aria-label="Zoom in"
        title="Zoom in (Ctrl + wheel)"
      >
        +
      </button>
    </div>
  )
}

/** The Export menu: the profile as an image, the table as CSV. */
function ExportMenu({ exports, numbers, type }: { exports: Exports; numbers: ProfileNumbers; type: EnergyType }) {
  const { exportProfiles, exportTable } = numbers
  return (
    <Menu
      label="Export"
      buttonClass="small"
      buttonLabel="Export ▾"
      title="The profile as PNG or SVG, the table as CSV"
      items={[
        {
          label: 'Profile as PNG',
          onSelect: exports.exportPng,
          disabled: !exportProfiles,
          title: 'At the size and resolution of the profile style (Style…)',
        },
        { label: 'Profile as SVG', onSelect: exports.exportSvg, disabled: !exportProfiles },
        { label: 'Table as CSV', onSelect: exports.exportCsv, disabled: !exportTable, title: csvTitle(type) },
      ]}
    >
      <Icon name="download" />
      Export
      <Icon name="chevron" />
    </Menu>
  )
}

/** The drawer's head: the pathways list's switch, the tabs, what the numbers are, and the
 * profile's zoom, style and exports. */
function DrawerHead({
  pathwaysShown,
  setLayout,
  tab,
  setTab,
  level,
  levelLabel,
  type,
  settings,
  numbers,
  zoom,
  onStyle,
  exports,
}: {
  pathwaysShown: boolean
  setLayout: SetLayout
  tab: DrawerTab
  setTab: (tab: DrawerTab) => void
  level: string | null
  levelLabel: string
  type: EnergyType
  settings: Settings | null
  numbers: ProfileNumbers
  zoom: Zoom
  onStyle: () => void
  exports: Exports
}) {
  const { shownProfiles } = numbers
  return (
    <div className="drawer-head">
      <button
        className="small"
        aria-pressed={pathwaysShown}
        onClick={() => setLayout((current) => ({ ...current, pathways: !current.pathways }))}
        title="Show or hide the pathways list, so the profile can take the drawer's full width"
      >
        <Icon name="panel" />
        Pathways
      </button>
      <div className="segmented" role="group" aria-label="Drawer tab">
        <button aria-pressed={tab === 'profile'} onClick={() => setTab('profile')} title="Energy profile">
          Profile
        </button>
        <button aria-pressed={tab === 'table'} onClick={() => setTab('table')} title="Energy table">
          Table
        </button>
      </div>
      <span className="muted small">
        {level
          ? `${energyTypeName(type, settings?.qh_temperature, settings?.qh_cutoff, settings?.standard_state, shownProfiles?.job_temperatures)} at ${levelLabel}`
          : 'No energies in this investigation yet'}
      </span>
      {type === 'G' && <GModelBadge models={shownProfiles?.g_models} />}
      <span className="spacer" />
      {tab === 'profile' && <ZoomControls zoom={zoom} disabled={!shownProfiles} />}
      {tab === 'profile' && (
        <button
          className="small"
          onClick={onStyle}
          disabled={!settings}
          title="Size, font, colours, connectors and labels of the profile and its saved images (D106)"
        >
          Style…
        </button>
      )}
      <ExportMenu exports={exports} numbers={numbers} type={type} />
    </div>
  )
}

/** D190: which saved profile the drawer shows, and its New, Rename, Duplicate and Delete. */
function ProfilePicker({
  pathways,
  profiles,
  setError,
}: {
  pathways: OpenPathways
  profiles: SavedProfiles
  setError: SetError
}) {
  const { stored, openId } = pathways
  const { renaming, setRenaming, rename, openProfile } = profiles
  return (
    <div className="profile-picker" role="group" aria-label="Saved profiles">
      {renaming !== null ? (
        <input
          aria-label="Profile name"
          value={renaming}
          maxLength={200}
          autoFocus
          onChange={(event) => setRenaming(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') rename(renaming)
            if (event.key === 'Escape') setRenaming(null)
          }}
          onBlur={() => rename(renaming)}
        />
      ) : (
        <select
          aria-label="Open profile"
          value={openId ?? ''}
          disabled={!stored?.length}
          onChange={(event) => profiles.show(stored?.find((profile) => profile.id === event.target.value))}
        >
          {!stored?.length && <option value="">No saved profiles</option>}
          {stored?.map((profile) => (
            <option key={profile.id} value={profile.id}>
              {profile.name}
            </option>
          ))}
        </select>
      )}
      <button
        className="small"
        onClick={() => profiles.newProfile().catch((err: unknown) => setError(errorText(err)))}
        title="A new, empty profile; every profile is saved as you go (D190)"
      >
        New
      </button>
      <Menu
        label="Profile actions"
        buttonClass="small"
        buttonLabel="Profile actions"
        items={[
          { label: 'Rename', onSelect: () => openProfile && setRenaming(openProfile.name), disabled: !openProfile },
          { label: 'Duplicate', onSelect: profiles.duplicateProfile, disabled: !openProfile },
          { label: 'Delete…', onSelect: () => profiles.setDeleting(true), disabled: !openProfile, danger: true },
        ]}
      >
        ⋯
      </Menu>
    </div>
  )
}

/** D194: moves one step, and with it every step after it, along the axis. */
function StepMoveRow({ tools, step }: { tools: StepTools; step: Step }) {
  const { labels, replace } = tools
  const { index, at, path, name } = step
  const by = path.shifts.find((shift) => shift.at === at)?.by ?? 0
  const move = (delta: number) => replace(index, { ...path, shifts: shifted(path.shifts, at, delta) })
  return (
    <>
      {/* Nothing in the row, and nothing above it, changes size as the step moves, so the arrows
          stay under the pointer for the next click. */}
      <p className="muted small step-move-caption" title="This step and every step after it move; the steps before stay put">
        Move {labels.get(path.ids[at])} and the steps after it along the axis
      </p>
      <div className="pathway-move" role="group" aria-label={`Move ${name} along the axis`}>
        <button
          className="small"
          disabled={by === 0}
          onClick={() => move(-1)}
          aria-label="Move back"
          title="Move this step and the ones after it one column back"
        >
          ←
        </button>
        <span className="move-by small" aria-label="Moved by">
          +{by}
        </span>
        <button
          className="small"
          disabled={by >= MAX_SHIFT}
          onClick={() => move(1)}
          aria-label="Move on"
          title="Move this step and the ones after it one column further along"
        >
          →
        </button>
        <button
          className="small quiet"
          disabled={path.shifts.length === 0}
          onClick={() => replace(index, { ...path, shifts: [] })}
          title="Put every step of this pathway back where the pathway places it"
        >
          {RESET_ENTRY}
        </button>
      </div>
    </>
  )
}

/** What follows an action's name: the mark of a list of choices, else its short value. */
function ActionMark({ item, listed }: { item: MenuItem; listed: boolean }) {
  if (item.items) return <span aria-hidden="true"> {listed ? '▴' : '▾'}</span>
  return item.aside && <span className="muted"> {item.aside}</span>
}

/** One action of a step as a button of its panel, with its choices below when they are listed. */
function StepAction({
  item,
  openAction,
  setOpenAction,
}: {
  item: MenuItem
  openAction: string | null
  setOpenAction: (label: string | null) => void
}) {
  const listed = openAction === item.label
  return (
    <div className="step-action">
      <button
        className="small"
        disabled={item.disabled}
        title={item.title}
        aria-haspopup={item.items ? 'true' : undefined}
        aria-expanded={item.items ? listed : undefined}
        onClick={() => (item.items ? setOpenAction(listed ? null : item.label) : item.onSelect())}
      >
        {item.label}
        <ActionMark item={item} listed={listed} />
      </button>
      {item.items && listed && (
        <div className="choices" role="group" aria-label={`${item.label}: choices`}>
          {item.items.map((choice, k) => (
            <button
              key={k}
              className="small"
              disabled={choice.disabled}
              title={choice.title}
              onClick={() => {
                setOpenAction(null)
                choice.onSelect()
              }}
            >
              {choice.label}
              {choice.aside && <span className="muted"> {choice.aside}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/** D314: the panel of the chosen step, in place of the pathways list: where it is, how far it is
 * moved along the axis, and every other action of its menu as a button. */
function StepPanel({
  tools,
  chosen,
  ways,
  selection,
}: {
  tools: StepTools
  chosen: ChosenStep
  ways: StepWays | null
  selection: StepSelection
}) {
  const { entry, at } = chosen
  const { path, name, at: index } = entry
  const step: Step = { index, at, path, name, ways }
  const { items, heading } = stepActions(tools, step)
  const back = () => {
    selection.setPicked(null)
    selection.setOpenAction(null)
  }
  return (
    <div
      className="step-panel"
      role="group"
      aria-label={`Step ${tools.labels.get(path.ids[at])}`}
    >
      <button className="small" onClick={back} autoFocus title="Back to the list of pathways (Escape)">
        ← All pathways
      </button>
      <p className="step-panel-head">
        <strong>{heading.title}</strong>
        <span className="muted small"> · {heading.detail}</span>
      </p>
      <StepMoveRow tools={tools} step={step} />
      {items
        .filter((item) => item.label !== MOVE_ENTRY && item.label !== RESET_ENTRY)
        .map((item) => (
          <StepAction
            key={item.label}
            item={item}
            openAction={selection.openAction}
            setOpenAction={selection.setOpenAction}
          />
        ))}
    </div>
  )
}

/** What the tooltip of a way on or in says, when it is a group or in one. */
function choiceTitle(choice: Choice): string | undefined {
  if (choice.kind === 'group') {
    return 'The group, valued by its representative; a member is taken by swapping the step afterwards'
  }
  return choice.group_label ? `${choice.label}, a member of ${choice.group_label}` : undefined
}

/** One way on or in as a button, with (D344) its energy; pointing at it marks its node on the
 * canvas. */
function ChoiceButton({
  canvas,
  choice,
  energy,
  point,
  take,
}: {
  canvas: Canvas
  choice: Choice
  energy: WayEnergy | undefined
  point: (id: string | null) => void
  take: (choice: Choice) => void
}) {
  const title = [choiceTitle(choice), energy?.title].filter(Boolean).join('. ')
  const place = placeText(canvas, choice.node_id)
  return (
    <button
      className="small"
      title={title || undefined}
      onMouseEnter={() => point(choice.node_id)}
      onMouseLeave={() => point(null)}
      onFocus={() => point(choice.node_id)}
      onBlur={() => point(null)}
      onClick={() => {
        // The button goes without the pointer leaving it.
        point(null)
        take(choice)
      }}
    >
      {choice.label}
      {choice.kind === 'group' && <span className="muted"> (group)</span>}
      {choice.group_label && <span className="muted"> in {choice.group_label}</span>}
      {/* D193: where it is, when inside a sub-investigation */}
      {place && <span className="muted"> {place}</span>}
      {energy && (
        <span className="muted way-energy">
          {energy.ts && ' ‡'} {energy.text}
        </span>
      )}
    </button>
  )
}

/** The ways on ("Continue with") or in ("Start before", D228) along the arrows, one button
 * each. Those against an arrow are in the menu of the first and the last step instead. */
function ChoiceRow({
  canvas,
  side,
  path,
  energies,
  point,
  take,
}: {
  canvas: Canvas
  side: BuildSide
  path: Path
  energies: Map<string, WayEnergy>
  point: (id: string | null) => void
  take: (choice: Choice) => void
}) {
  const label = side === 'after' ? 'Continue with' : 'Start before'
  const choices = side === 'after' ? path.choices : path.before
  const ways = offeredWays(path).filter((way) => way.side === side)
  if (!ways.length) return null
  return (
    <div className="choices" role="group" aria-label={label}>
      <span className="muted small">{label}:</span>
      {ways.map((way) => (
        <ChoiceButton
          key={way.id}
          canvas={canvas}
          choice={choices.find((choice) => choice.node_id === way.id)!}
          energy={energies.get(candidateKey(way))}
          point={point}
          take={take}
        />
      ))}
    </div>
  )
}

/** What the pathways list and its rows can do. */
type ListControls = {
  edits: PathEdits
  selection: StepSelection
  menu: StepMenuControls
  onSelectNode: (id: string) => void
  onTurnover?: (ids: string[], name: string) => void
  onSterics: (ids: string[]) => void
  /** D344: the ways' energies, and marking on the canvas the node a way's button points at. */
  energies: Map<string, WayEnergy>
  point: (id: string | null) => void
}

/** The head of one pathway: whether it is drawn, its colour and name, and what acts on all of it. */
function PathwayHead({ entry, swatch, controls }: { entry: NamedPath; swatch: string; controls: ListControls }) {
  const { path, at: index, name, branched } = entry
  const { edits, onTurnover, onSterics } = controls
  return (
    <div className="pathway-head">
      <input
        type="checkbox"
        checked={path.shown}
        onChange={(event) => edits.replace(index, { ...path, shown: event.target.checked })}
        aria-label={`Show ${name} on the figure`}
        title="Show on the figure; any number of pathways may be drawn together (D190)"
      />
      <PathwayColour
        name={name}
        colour={swatch}
        chosen={path.colour}
        fallback={branched ? 'Branch colour' : 'Default colour'}
        onChange={(next) => edits.replace(index, { ...path, colour: next })}
      />
      <strong>{name}</strong>
      <span className="spacer" />
      <button
        className="small"
        aria-pressed={path.building}
        aria-label={`Build ${name} on the canvas`}
        title="Marks this pathway on the canvas and puts “+ Next” on the nodes it can go on to; click again to stop"
        onClick={() => edits.build(index, !path.building)}
      >
        Build
      </button>
      <button
        className="small"
        disabled={path.ids.length < 2}
        onClick={() =>
          edits.replace(index, {
            ...path,
            ids: path.ids.slice(0, -1),
            choices: [],
            transitions: [],
            shifts: path.shifts.filter((shift) => shift.at < path.ids.length - 1),
          })
        }
        title="Remove the last node; every way on from the node before is offered again (D189)"
      >
        Undo step
      </button>
      {onTurnover && closesCycle(path.ids) && (
        <button
          className="small"
          onClick={() => onTurnover(path.ids, name)}
          title="TOF of this closed cycle from the energetic-span model (D86)"
        >
          Turnover
        </button>
      )}
      <button
        className="small"
        onClick={() => onSterics(path.ids)}
        title="Buried volume and steric maps along this pathway; a group counts through its representative (D81)"
      >
        Sterics
      </button>
      <button
        className="small"
        onClick={() => edits.remove(index, path, `Removed “${name}”.`)}
        aria-label={`Remove pathway ${name}`}
        title="Remove this pathway from the profile; Undo below the list puts it back (D221)"
      >
        ✕
      </button>
    </div>
  )
}

/** The steps of a pathway as names joined by arrows; each opens its panel or its menu. */
function PathwayNodes({
  entry,
  labels,
  controls,
}: {
  entry: NamedPath
  labels: Map<string, string>
  controls: ListControls
}) {
  const { path, at: index } = entry
  const { selection, menu, onSelectNode } = controls
  return (
    <p className="pathway-nodes">
      {path.ids.map((id, i) => (
        <span key={i}>
          {i > 0 && ' → '}
          {path.shifts.some((shift) => shift.at === i) && (
            <span className="shift-mark" title="Moved later along the axis, with the steps after it (D194)">
              {`+${path.shifts.find((shift) => shift.at === i)?.by} `}
            </span>
          )}
          <button
            className="link"
            title="Select it on the canvas and show everything this step can do; a right-click opens the same as a menu"
            onClick={() => {
              onSelectNode(id)
              selection.choose(index, i, path)
            }}
            onContextMenu={(event) => {
              event.preventDefault()
              menu.openStep(event.currentTarget, index, i, path)
            }}
          >
            {labels.get(id)}
          </button>
          {i === path.ids.length - 1 && closesCycle(path.ids) && (
            <span className="cycle-mark" title="Cycle closed">
              {' '}
              ↻
            </span>
          )}
        </span>
      ))}
    </p>
  )
}

/** One pathway of the list: its head, its steps and the ways to grow it at either end. */
function PathwayCard({
  canvas,
  labels,
  entry,
  swatch,
  controls,
}: {
  canvas: Canvas
  labels: Map<string, string>
  entry: NamedPath
  swatch: string
  controls: ListControls
}) {
  const { path, at: index, name } = entry
  const { edits, energies, point } = controls
  return (
    <div
      className={`pathway${path.shown ? '' : ' hidden-path'}`}
      role="group"
      aria-label={`Pathway ${name}`}
    >
      <PathwayHead entry={entry} swatch={swatch} controls={controls} />
      <ChoiceRow
        canvas={canvas}
        side="before"
        path={path}
        energies={energies}
        point={point}
        take={(choice) => edits.extendBack(index, path, choice.node_id)}
      />
      <PathwayNodes entry={entry} labels={labels} controls={controls} />
      {closesCycle(path.ids) && <p className="muted small">Cycle closed.</p>}
      <ChoiceRow
        canvas={canvas}
        side="after"
        path={path}
        energies={energies}
        point={point}
        take={(choice) => edits.extend(index, path, [...path.ids, choice.node_id])}
      />
    </div>
  )
}

/** D221: a pathway through a node deleted since: what is left of it, and a button to drop it. */
function LostPathway({ entry, labels, edits }: { entry: NamedPath; labels: Map<string, string>; edits: PathEdits }) {
  const { path, at: index } = entry
  const left = path.ids.filter((id) => labels.has(id))
  const gone = path.ids.length - left.length
  const name = left.map((id) => labels.get(id)).join(' → ') || 'no node left'
  return (
    <div className="pathway lost-path" role="group" aria-label="Pathway that lost a node">
      <div className="pathway-head">
        <strong>Not drawn: {gone === 1 ? 'a node' : `${gone} nodes`} on it {gone === 1 ? 'was' : 'were'} deleted</strong>
        <button
          className="small"
          onClick={() => edits.remove(index, path, 'Removed the pathway that lost a node.')}
          aria-label="Remove the pathway that lost a node"
          title="Remove what is left of this pathway from the profile"
        >
          ✕
        </button>
      </div>
      <p className="pathway-nodes muted">What is left: {name}</p>
    </div>
  )
}

/** D221: what the list last did on its own account, with Undo after a removal. */
function PathwayNotice({ edits }: { edits: PathEdits }) {
  const { notice, restore } = edits
  if (!notice) return null
  return (
    <p className="pathway-notice small" role="status">
      {notice.text}
      {notice.undo && (
        <>
          {' '}
          <button className="link" onClick={() => notice.undo && restore(notice.undo)}>
            Undo
          </button>
        </>
      )}
    </p>
  )
}

/** The two ways to add a pathway: at the selected node, or along a branch. */
function AddPathway({
  canvas,
  selectedId,
  additions,
}: {
  canvas: Canvas
  selectedId: string | null
  additions: NewPathways
}) {
  return (
    <div className="pathway-add">
      <button className="small" onClick={additions.startAtSelection} disabled={!selectedId}>
        Start at selected node
      </button>
      <select
        aria-label="Add branch pathway"
        value=""
        onChange={(event) => event.target.value && additions.addBranch(event.target.value)}
      >
        <option value="">Add a branch…</option>
        {canvas.branches.map((branch) => (
          <option key={branch.id} value={branch.id}>
            {branch.name || 'Unnamed branch'}
          </option>
        ))}
      </select>
    </div>
  )
}

/** D205: the node the profile's pathways are relative to. */
function ReferencePicker({
  reference,
  onPaths,
  labels,
  setProfileRef,
}: {
  reference: string | null
  onPaths: Set<string>
  labels: Map<string, string>
  setProfileRef: (id: string | null) => void
}) {
  return (
    <label className="field">
      <span>Reference</span>
      <select
        aria-label="Reference node"
        value={reference ?? ''}
        title="The node every pathway in this profile is relative to; the node cards keep their own (D205)"
        onChange={(event) => setProfileRef(event.target.value || null)}
      >
        {[...onPaths].map((id) => (
          <option key={id} value={id}>
            {labels.get(id)}
          </option>
        ))}
      </select>
    </label>
  )
}

/** The side column: the saved profile, then either its pathways or the chosen step's panel. */
function PathwayList({
  canvas,
  shown,
  chosenStep,
  stepWays,
  stepTools,
  controls,
  pathways,
  profiles,
  additions,
  selectedId,
  reference,
  setError,
  errorLine,
}: {
  canvas: Canvas
  shown: Pathways
  chosenStep: ChosenStep | null
  stepWays: StepWays | null
  stepTools: StepTools
  controls: ListControls
  pathways: OpenPathways
  profiles: SavedProfiles
  additions: NewPathways
  selectedId: string | null
  reference: string | null
  setError: SetError
  errorLine: ReactNode
}) {
  const { labels } = stepTools
  const { listed, lost, livePaths, swatchOf, onPaths } = shown
  return (
    <div className="pathways" aria-label="Pathways">
      <ProfilePicker pathways={pathways} profiles={profiles} setError={setError} />
      {chosenStep && <StepPanel tools={stepTools} chosen={chosenStep} ways={stepWays} selection={controls.selection} />}
      {!chosenStep && listed.map((entry) => (
        <PathwayCard
          key={entry.at}
          canvas={canvas}
          labels={labels}
          entry={entry}
          swatch={swatchOf(entry.at, entry.colour, entry.path)}
          controls={controls}
        />
      ))}
      {!chosenStep &&
        lost.map((entry) => <LostPathway key={entry.at} entry={entry} labels={labels} edits={controls.edits} />)}
      <PathwayNotice edits={controls.edits} />
      <AddPathway canvas={canvas} selectedId={selectedId} additions={additions} />
      {livePaths.length > 0 && (
        <ReferencePicker
          reference={reference}
          onPaths={onPaths}
          labels={labels}
          setProfileRef={pathways.setProfileRef}
        />
      )}
      {errorLine}
    </div>
  )
}

/** What the main area draws from. */
type ContentProps = {
  canvas: Canvas
  labels: Map<string, string>
  branches: Map<string, Branch>
  shown: Pathways
  numbers: ProfileNumbers
  tab: DrawerTab
  zoom: number | null
  style: ReturnType<typeof styleOf>
  settings: Settings | null
  dark: boolean
  type: EnergyType
  reference: string | null
  selectedId: string | null
  onSelectNode: (id: string) => void
  choose: StepSelection['choose']
  openStepAt: StepMenuControls['openStepAt']
  additions: NewPathways
}

/** The energy profile's chart, where a level can be clicked or right-clicked. */
function ProfileTab({
  data,
  shown,
  branches,
  zoom,
  style,
  settings,
  dark,
  selectedId,
  onSelectNode,
  choose,
  openStepAt,
}: ContentProps & { data: Profiles }) {
  const { drawn, series } = shown
  return (
    <ProfileChart
      data={data}
      {...series}
      settings={settings}
      size={zoom === null ? undefined : { width: style.width * zoom, height: style.height * zoom }}
      textScale={SCREEN_TEXT}
      dark={dark}
      pointing={{
        selectedId,
        onSelect: onSelectNode,
        // D314: the click also chooses the step, and a right-click opens its actions.
        onChoose: (pathway, position, point) => {
          const entry = drawn[pathway]
          if (entry?.path.ids[position] === point.id) choose(entry.at, position, entry.path)
        },
        onMenu: (pathway, position, point, at) => {
          const entry = drawn[pathway]
          if (entry?.path.ids[position] === point.id) openStepAt(at.x, at.y, entry.at, position, entry.path)
        },
        branchName: (id) => {
          const branch = branches.get(id)
          return branch && (branch.name || 'Unnamed branch')
        },
      }}
    />
  )
}

/** The buttons of the empty drawer: the first branches' pathways, or one at the selected node. */
function FirstPathwayButtons({
  canvas,
  selectedId,
  additions,
}: {
  canvas: Canvas
  selectedId: string | null
  additions: NewPathways
}) {
  return (
    <>
      {canvas.branches
        .filter((branch) => canvas.nodes.some((node) => node.branch_id === branch.id))
        .slice(0, 3)
        .map((branch, index) => (
          <button key={branch.id} className={index === 0 ? 'primary' : undefined} onClick={() => additions.addBranch(branch.id)}>
            <Icon name="branch" />
            Pathway of {branch.name || 'Unnamed branch'}
          </button>
        ))}
      <button
        onClick={additions.startAtSelection}
        disabled={!selectedId}
        title={selectedId ? undefined : 'Select a node on the canvas first'}
      >
        <Icon name="target" />
        Start at the selected node
      </button>
    </>
  )
}

/** The profile or the table, or why there is nothing to draw. */
function DrawerContent(props: ContentProps) {
  const { shown, numbers, tab, selectedId, branches, labels } = props
  const { shownProfiles, shownTable } = numbers
  if (!shown.livePaths.length && shown.listed.length) {
    return (
      <EmptyState compact icon="chart" title="No pathway shown">
        Tick “Show on the figure” beside a pathway to draw it; any number can be drawn together.
      </EmptyState>
    )
  }
  if (!shown.livePaths.length) {
    return (
      <EmptyState
        compact
        icon="chart"
        title="No pathways yet"
        actions={<FirstPathwayButtons canvas={props.canvas} selectedId={selectedId} additions={props.additions} />}
      >
        A pathway follows the transitions you drew and shows them as an energy profile and a table. Add a
        branch&apos;s pathway, or select a node on the canvas and start one there.
      </EmptyState>
    )
  }
  if (tab === 'profile') {
    return shownProfiles && <ProfileTab {...props} data={shownProfiles} />
  }
  return (
    shownTable && (
      <EnergyTableView
        table={shownTable}
        type={props.type}
        reference={props.reference ? (labels.get(props.reference) ?? null) : null}
        colourOf={(id) => branches.get(id)?.colour}
        selectedId={selectedId}
      />
    )
  )
}

/** The drawer's main area, which the zoomed profile is dragged around in. */
function DrawerMain({
  zoom,
  errorLine,
  ...content
}: Omit<ContentProps, 'zoom'> & {
  zoom: Zoom
  /** Given while the pathways list, which otherwise shows the error, is hidden. */
  errorLine: ReactNode
}) {
  const { mainRef } = zoom
  const { tab, shown, numbers } = content
  const panning = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null)
  const zoomClass = zoom.zoom === null ? ' fit' : ' zoomed'
  return (
    <div
      ref={mainRef}
      className={`drawer-main${tab === 'profile' ? zoomClass : ''}`}
      onPointerDown={(event) => {
        const el = mainRef.current
        if (!el || zoom.zoom === null || tab !== 'profile' || event.button !== 0) return
        panning.current = { x: event.clientX, y: event.clientY, left: el.scrollLeft, top: el.scrollTop, moved: false }
      }}
      onPointerMove={(event) => {
        const el = mainRef.current
        const start = panning.current
        if (!el || !start) return
        // Held only once it moves, so a click still reaches a level on the chart (D181).
        if (!start.moved && Math.hypot(event.clientX - start.x, event.clientY - start.y) < 4) return
        if (!start.moved) event.currentTarget.setPointerCapture(event.pointerId)
        start.moved = true
        el.scrollLeft = start.left - (event.clientX - start.x)
        el.scrollTop = start.top - (event.clientY - start.y)
      }}
      onPointerUp={() => (panning.current = null)}
    >
      {errorLine}
      {numbers.request && !numbers.shownResult && <p role="status">Loading energy results…</p>}
      {shown.livePaths.length > 0 && <EnergyNotes notes={numbers.shownProfiles?.notes} />}
      <DrawerContent {...content} zoom={zoom.zoom} />
    </div>
  )
}

/** What opens over the drawer: deleting a profile, the profile style, a step's menu and the
 * sterics along a pathway. */
function DrawerDialogs({
  canvas,
  profiles,
  settings,
  onSettings,
  styling,
  setStyling,
  numbers,
  shown,
  menu,
  stepTools,
  sterics,
  setSterics,
}: {
  canvas: Canvas
  profiles: SavedProfiles
  settings: Settings | null
  onSettings?: (settings: Settings) => void
  styling: boolean
  setStyling: (styling: boolean) => void
  numbers: ProfileNumbers
  shown: Pathways
  menu: StepMenuControls
  stepTools: StepTools
  /** The pathway whose nodes' sterics are compared. */
  sterics: string[] | null
  setSterics: (ids: null) => void
}) {
  const { openProfile } = profiles
  const { stepMenu } = menu
  return (
    <>
      {profiles.deleting && openProfile && (
        <ConfirmDialog
          title="Delete profile"
          action={profiles.deleteProfile}
          onDone={() => profiles.setDeleting(false)}
          onClose={() => profiles.setDeleting(false)}
        >
          <p>Delete the profile “{openProfile.name}” and its pathways? The nodes and their energies are kept.</p>
        </ConfirmDialog>
      )}
      {styling && settings && (
        <ProfileStyleDialog
          settings={settings}
          preview={numbers.shownProfiles ? { data: numbers.shownProfiles, ...shown.series } : null}
          onSave={(profile_style) => api.saveSettings({ profile_style }).then((next) => onSettings?.(next))}
          onClose={() => setStyling(false)}
        />
      )}
      {stepMenu && (
        <ContextMenu
          x={stepMenu.x}
          y={stepMenu.y}
          content={() => stepMenuContent(stepTools, shown.listed, stepMenu)}
          onClose={() => menu.setStepMenu(null)}
        />
      )}
      {sterics && (
        <CompareStericsDialog
          nodes={pathwayNodes(canvas, sterics)}
          title="Nodes along the pathway; groups through their representatives"
          onClose={() => setSterics(null)}
        />
      )}
    </>
  )
}

type EnergyDrawerProps = {
  canvas: Canvas
  settings: Settings | null
  level: string | null
  levelLabel: string
  /** D161: add each node's counterpoise BSSE at the level. */
  bsse?: boolean
  type: EnergyType
  /** The node cards' reference: a profile's first reference when it is on its pathways (D205). */
  referenceId: string | null
  selectedId: string | null
  refreshKey: number
  onSelectNode: (id: string) => void
  /** D106: the app's settings after the profile style was saved. */
  onSettings?: (settings: Settings) => void
  /** The pathways shown and the open profile's reference (D205), for the read-only copy (D79). */
  onPathsChange?: (paths: DrawerPath[], referenceId: string | null) => void
  /** D86: a saved turnover from a closed pathway, opened in the Analyses view. */
  onTurnover?: (ids: string[], name: string) => void
  /** D105: the tab and the open profile (D190) to start with, as the investigation remembered them. */
  saved?: DrawerView
  /** A247: the nodes of the pathway that was being built when this drawer replaced another. */
  resumeBuild?: string[]
  /** A247: the saved profiles are read and `resumeBuild` is used up. */
  onResumed?: () => void
  /** D105: the tab and the open profile, whenever they change, to be remembered. */
  onViewChange?: (view: DrawerView) => void
  /** D184: "Start energy pathway here" from a right-click menu or the palette. */
  asked?: Request | null
  /** Whether the drawer is shown: while it is not, it asks the server for no numbers or ways. */
  open: boolean
  /** D226: the profile figure that was asked for (`figure:svg`, `figure:png`), or why not. */
  onFigure?: (figure: { name: string; blob: Blob } | { error: string }) => void
  /** Names the table's file (D330). */
  investigationName: string
  /** D344: the pathway being built and the node pointed at, for the canvas; null for neither. */
  onBuildChange?: (build: CanvasBuild | null) => void
}

/** WF-08 bottom drawer: pathways chosen along edges, the energy profile and the energy table. */
export function EnergyDrawer({
  canvas,
  settings,
  level,
  levelLabel,
  bsse = false,
  type,
  referenceId,
  selectedId,
  refreshKey,
  onSelectNode,
  onSettings,
  onPathsChange,
  onTurnover,
  saved,
  resumeBuild,
  onResumed,
  onViewChange,
  asked,
  open,
  onFigure,
  investigationName,
  onBuildChange,
}: EnergyDrawerProps) {
  const [tab, setTab] = useState<DrawerTab>(saved?.tab ?? 'profile')
  const [error, setError] = useState<string | null>(null)
  const [sterics, setSterics] = useState<string[] | null>(null)
  const [styling, setStyling] = useState(false)
  const style = styleOf(settings)
  const { layout, setLayout } = useDrawerLayout()
  const zoom = useProfileZoom(tab, style)

  const pathways = useOpenPathways(saved?.profile_id ?? null)
  const { stored } = pathways
  const selection = useStepSelection(setLayout)
  const menu = useStepMenu()
  const edits = usePathEdits(pathways, selection.setPicked, setError)
  const { labels, branches, shown, chosenStep, keptReference, reference } = useDrawnPathways({
    canvas,
    pathways,
    picked: selection.picked,
    referenceId,
    style,
    tab,
    onPathsChange,
    onViewChange,
  })
  const { livePaths } = shown

  const request = profileRequest({ livePaths, reference, level, type, unit: settings?.energy_unit, bsse })
  const outputs = useAskedOutputs()
  // A figure asked for is made also with the drawer closed, so its numbers are fetched then too.
  const wanted = open || outputs.figureAsked !== null
  const numbers = useProfileNumbers({ request, refreshKey, wanted, setError })

  const graphKey = useWaysOn(canvas, pathways, refreshKey, open)
  const energies = useWayEnergies({ request, listed: shown.listed, labels, settings, refreshKey, open })
  const point = useBuildReport({ shown, labels, energies, open, onBuildChange })
  const stepWays = useStepWays(selection, chosenStep, graphKey, open)

  const { profiles, additions } = useProfileChanges({
    canvas,
    branches,
    labels,
    selectedId,
    saved,
    resumeBuild,
    onResumed,
    asked,
    pathways,
    keptReference,
    selection,
    menu,
    edits,
    outputs,
    setError,
  })

  const dark = useTheme() === 'dark' // D185: on screen only; the saved figure stays light
  const exports = useExports({
    numbers,
    shown,
    settings,
    style,
    loaded: stored !== null,
    profileName: profiles.openProfile?.name,
    investigationName,
    outputs,
    onFigure,
    setError,
  })

  const stepTools = stepToolsOf({ canvas, labels, edits, selection, additions })
  const controls: ListControls = {
    edits, selection, menu, onSelectNode, onTurnover, onSterics: setSterics, energies, point,
  }
  const shownError = numbers.shownResult?.error ?? error
  const errorLine = shownError && (
    <p role="alert" className="error small">
      {shownError}
    </p>
  )

  return (
    <section className="drawer" aria-label="Energy drawer" style={{ height: drawerHeight(layout.height) }}>
      <DrawerResizeHandle height={layout.height} setLayout={setLayout} />
      <DrawerHead
        pathwaysShown={layout.pathways}
        setLayout={setLayout}
        tab={tab}
        setTab={setTab}
        level={level}
        levelLabel={levelLabel}
        type={type}
        settings={settings}
        numbers={numbers}
        zoom={zoom}
        onStyle={() => setStyling(true)}
        exports={exports}
      />
      <div className="drawer-body">
        {layout.pathways && (
          <PathwayList
            canvas={canvas}
            shown={shown}
            chosenStep={chosenStep}
            stepWays={stepWays}
            stepTools={stepTools}
            controls={controls}
            pathways={pathways}
            profiles={profiles}
            additions={additions}
            selectedId={selectedId}
            reference={reference}
            setError={setError}
            errorLine={errorLine}
          />
        )}
        <DrawerMain
          zoom={zoom}
          errorLine={!layout.pathways && errorLine}
          canvas={canvas}
          labels={labels}
          branches={branches}
          shown={shown}
          numbers={numbers}
          tab={tab}
          style={style}
          settings={settings}
          dark={dark}
          type={type}
          reference={reference}
          selectedId={selectedId}
          onSelectNode={onSelectNode}
          choose={selection.choose}
          openStepAt={menu.openStepAt}
          additions={additions}
        />
      </div>
      <DrawerDialogs
        canvas={canvas}
        profiles={profiles}
        settings={settings}
        onSettings={onSettings}
        styling={styling}
        setStyling={setStyling}
        numbers={numbers}
        shown={shown}
        menu={menu}
        stepTools={stepTools}
        sterics={sterics}
        setSterics={setSterics}
      />
    </section>
  )
}
