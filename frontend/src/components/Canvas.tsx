import {
  Background,
  BaseEdge,
  ConnectionMode,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  getNodesBounds,
  getViewportForBounds,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  useConnection,
  useReactFlow,
  useNodesStore,
  useReactFlowStoreApi,
  useUpdateNodeInternals,
  type Connection,
  type Edge,
  type EdgeProps,
  type InternalNode,
  type Node as FlowNode,
  type NodeChangeset,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { createPortal } from 'react-dom'
import { toPng, toSvg } from 'html-to-image'
import {
  createContext,
  memo,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type DragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent,
  type RefObject,
} from 'react'
import {
  FADED_STATUSES,
  formatDelta,
  pathChip,
  speciesChip,
  STATUS_LABEL,
  type Canvas as CanvasData,
  type Confidence,
  type Group,
  type GroupLayout,
  type Node,
  type Note,
  type NoteLayout,
  type PathOnEdge,
  type SubInvestigation,
  SIDES,
  isSide,
  type Side,
  type Transition,
  type TransitionSides,
} from '../api'
import { MoleculeSketch } from './MoleculeSketch'
import { BuildLine, BuildMark } from './BuildMarks'
import { BuildContext, useBuildMarks } from '../buildContext'
import type { BuildSide, CanvasBuild } from '../canvasBuild'
import { useTheme } from '../theme'
import { colourToken, download, stepOf } from '../util'
import { CardNotes, type NoteActions } from './CanvasNotes'
import { noteTitle } from '../notes'
import { Icon } from '../icons'
import { EmptyState } from './EmptyState'
import { Menu } from './MoreMenu'
import { cardEnergy, cardWarnings, minus, type CanvasEnergy, type CardEnergy } from '../cardEnergy'
import { memberShare, populationSummary } from '../populations'
import { curveOf, LabelPlacer, leaderEnd, pointAt, type Curve, type Rect } from '../labelLayout'
import { dialogOpen, useRequest, type Request } from '../commands'
import { chainOf, contentsText, isWithin, openInside, placeOf, subName, subsOf, visibleCanvases, canvasName } from '../subCanvas'
import { facingSides, tidy, TIDY_MODES, type Positions, type TidyBox, type TidyLink, type TidyMode } from '../tidy'
import { useStable, useStableOptional } from '../stable'

import type { Filters, Selection, ViewMode } from '../canvasView'
import type { Rotation } from '../chem'
import { nodeName } from '../names'
import { paperLine } from '../reported'

const NO_BRANCH = '#98a2b3'

function speciesChips(transition: Transition): TransitionData['species'] {
  return transition.species.map((species) => ({
    text: speciesChip(species),
    direction: species.direction,
    title: `${species.label}${species.formula ? ` (${species.formula})` : ''} ${species.direction} here`,
  }))
}
const POSITION: Record<Side, Position> = {
  top: Position.Top,
  right: Position.Right,
  bottom: Position.Bottom,
  left: Position.Left,
}

/** D76: a handle on each side of a box; an arrow can leave from or arrive at any of them. The
 * canvas connects in loose mode, so every handle is both a start and an end. */
function SideHandles() {
  return (
    <>
      {SIDES.map((side) => (
        <Handle key={side} id={side} type="source" position={POSITION[side]} />
      ))}
    </>
  )
}

/** D175: wide enough for the label and the energy in one row at 14 and 15 px. */
const NODE_WIDTH = 188
const MEMBER_CELL = { compact: { w: 208, h: 86 }, energy: { w: 208, h: 86 }, structure: { w: 208, h: 196 } }

export type { CanvasEnergy } from '../cardEnergy'

/** D176: an edge's ΔX, "ΔG" (or "ΔG‡" for a barrier) and the number apart; no number is "n/a"
 * with its reason as a tooltip. */
type EdgeEnergy = { type: string; value: string | null; title: string; barrier: boolean }
/** D175: the energy on a card: a small muted "ΔG", the number bold with a real minus sign. */
function CardEnergyText({ energy, below }: { energy: CardEnergy; below: boolean }) {
  return (
    <span
      className={`cnode-energy${energy.value === null ? ' na' : ''}${energy.missing ? ' note' : ''}${below ? ' below-structure' : ''}`}
      title={energy.title}
    >
      {energy.value === null ? (
        (energy.missing ?? '—')
      ) : (
        <>
          <span className="cnode-energy-type">{energy.type}</span> {minus(energy.value)}
        </>
      )}
    </span>
  )
}
/** D343, FR-PANEL-18: what a paper reports, on a line of its own, never as the card's energy. */
function CardPaperLine({ node }: { node: Node }) {
  const line = paperLine(node.reported)
  if (!line) return null
  return (
    <span className="cnode-paper" title={line.title}>
      <Icon name="book" /> {line.text}
    </span>
  )
}
/** The height `CardPaperLine` adds to a card. */
const PAPER_LINE = 18
/** A group's grid cell: taller when a member's card has the paper line. */
function memberCell(mode: ViewMode, members: (Node | undefined)[]) {
  const cell = MEMBER_CELL[mode]
  const paper = members.some((member) => member?.reported?.length)
  return paper ? { w: cell.w, h: cell.h + PAPER_LINE } : cell
}
function cardHeightOf(mode: ViewMode, node: Node): number {
  return CARD_HEIGHT[mode] + (node.reported?.length ? PAPER_LINE : 0)
}
const GROUP_HEADER = 48
/** D193: an expanded sub-investigation's header, the margin round its inside, and the size the
 * cards inside are taken to have when the box is sized round them (they are measured only once
 * drawn; a card dragged past the edge grows the box). */
const SUB_HEADER = 44
const SUB_PAD = 24
const CARD_HEIGHT: Record<ViewMode, number> = { compact: 78, energy: 78, structure: 196 }
// D211: across, a card's width and room for the arrow's labels (as Tidy with springs leaves, D209).
const STUB_GAP = { x: NODE_WIDTH + 240, y: 84 }
/** About the height of a rim stub (`.cstub`), to centre it on the box it joins. */
const STUB_HEIGHT = 48

type StructureData = {
  node: Node
  colour: string
  stepName: string | null
  mode: ViewMode
  faded: boolean
  representative: boolean
  energy: CardEnergy | null
  /** The group this node is drawn in place of, when the filters leave it alone (A23). */
  standsFor?: string
  /** D85, D87: the notes on the card, on its corners or floating. */
  notes: Note[]
  noteActions: NoteActions
  /** D197: its population % in its group, when the group shows them. */
  share?: { text: string; title: string; counted: boolean } | null
}

const NO_NOTES: Note[] = []
type GroupData = {
  group: Group
  colour: string
  stepName: string | null
  memberCount: number
  representativeLabel: string | null
  /** The representative's geometry, drawn on the collapsed group in structure mode (D68). */
  representativeXyz: string | null
  /** The representative's saved 3D orientation, so the group draws it as its own card does. */
  representativeRotation: Rotation | null
  mode: ViewMode
  ts: boolean
  expanded: boolean
  onToggle: (id: string) => void
  onLayout: (id: string, layout: GroupLayout) => void
  /** D89: opens the member order list; none in the read-only copy. */
  onOrder?: (id: string) => void
  energy: CardEnergy | null
  /** D85: the notes on its members, shown as a count while it is collapsed. */
  memberNotes: Note[]
  /** D158: each member's warnings, "label: code: message", marked on the group's head. */
  memberWarnings: string[]
  /** D197: what its members' population % are of, when it shows them. */
  population: { text: string; title: string } | null
}
/** D193: a sub-investigation's box: closed (its face and what it holds), or expanded in place
 * around its inside. Its own canvas is opened with Open or a double-click (A128). */
type SubData = {
  sub: SubInvestigation
  /** The node whose structure the closed box shows, only as a picture (Q59). */
  face: Node | null
  mode: ViewMode
  expanded: boolean
  /** Nodes and transitions inside with something open (the overview's open items). */
  open: number
  onToggle: (id: string) => void
  onOpen?: (id: string) => void
}
/** D193: with a sub-investigation open, a neighbour outside it that a crossing edge joins,
 * faded at the rim; a click goes out to it. */
type StubData = { label: string; where: string; ts: boolean; colour: string }

type TransitionData = {
  /** The transitions this line stands for; more than one between two collapsed groups (A24). */
  ids: string[]
  /** D70: of several, the one joining the groups' representatives, whose ΔX the line shows. */
  representative: string | null
  colour: string
  direct: boolean
  crossBranch: boolean
  status: string
  faded: boolean
  energy: EdgeEnergy | null
  /** D176: of `ids`, those that end at a transition state (a TS node, or a group whose
   * representative is one, D111): their ΔX is a barrier. */
  intoTs: string[]
  /** D69: free species joining ("+ propene") or leaving ("− C₂H₄") on the edge. */
  species: { text: string; direction: string; title: string }[]
  /** W-BALANCE messages, when the atoms or charge do not balance. */
  warnings: string[]
  /** D121: the scan paths run on the edge, and the chip that stands for them. */
  scanPaths: PathOnEdge[]
  paths: { text: string; title: string; missed: boolean } | null
  /** D264: an open proposal of Claude's on the line and its confidence, shown as a badge. */
  proposal: { id: string; confidence: Confidence } | null
}

/** D121: what clicking an edge's scan path chip does (the edge's id). */
const PathChipClick = createContext<((transitionId: string) => void) | null>(null)
/** D264: a proposal's badge selects its edge, whose panel has the review. */
const ProposalClick = createContext<((transitionId: string) => void) | null>(null)

/** D184: what a right-click on the canvas was on: a node card, a group, an arrow, the
 * selection's box, or the empty canvas (with the canvas position under the pointer). */
export type CanvasTarget =
  | { kind: 'node' | 'group' | 'edge' | 'sub'; id: string }
  | { kind: 'selection' }
  | { kind: 'pane'; at: { x: number; y: number } }
/** D207: the arrow sides a springs Tidy turned, by transition id, before and after. */
export type TidySides = { before: Record<string, TransitionSides>; after: Record<string, TransitionSides> }
/** D184: a right-click at a point of the window on something of the canvas. */
export type CanvasContextMenu = (target: CanvasTarget, point: { x: number; y: number }) => void

const StructureNode = memo(function StructureNode({ id, data, selected }: NodeProps<FlowNode<StructureData>>) {
  const { node, colour, stepName, mode, faded, representative, energy } = data
  // D299: with the warnings of the value shown at its level.
  const warned = cardWarnings(node.warnings, energy)
  const warnings = warned.join('\n')
  // D175: a planned node's card is dashed, so it reads apart from a computed one at a glance.
  const planned = node.status === 'planned'
  return (
    <>
    <BuildMark id={id} />
    <div
      className={`cnode${selected ? ' selected' : ''}${faded ? ' faded' : ''}${planned ? ' planned' : ''}${representative ? ' representative' : ''}`}
      style={{ ['--branch' as string]: colour }}
      data-testid="canvas-node"
    >
      <SideHandles />
      <div className="cnode-head">
        <span className="cnode-label">{node.label || <em>Untitled node</em>}</span>
        {representative && (
          <span className="rep-mark" title="Representative of its group">
            ★
          </span>
        )}
        {warned.length > 0 && (
          <span className="warn-icon" role="img" aria-label="Has warnings" title={warnings}>
            ⚠
          </span>
        )}
        {node.role === 'transition_state' && (
          <span className="ts-mark" title="Transition state">
            TS
          </span>
        )}
        {energy && mode !== 'structure' && <CardEnergyText energy={energy} below={false} />}
      </div>
      {mode === 'structure' && (
        <MoleculeSketch xyz={node.xyz} rotation={node.view_rotation} width={NODE_WIDTH - 24} height={120} />
      )}
      {energy && mode === 'structure' && <CardEnergyText energy={energy} below />}
      <CardPaperLine node={node} />
      <div className="cnode-meta">
        <span className={`status status-${node.status}`}>{STATUS_LABEL[node.status]}</span>
        {stepName && <span className="cnode-step">{stepName}</span>}
        {data.share && (
          <span className={`cnode-share${data.share.counted ? '' : ' na'}`} title={data.share.title}>
            {data.share.text}
          </span>
        )}
      </div>
      <CardNotes notes={data.notes} actions={data.noteActions} />
    </div>
    </>
  )
})

/** What the layout button of an expanded group does next (A21). */
const LAYOUT_BUTTON: Record<GroupLayout, { label: string; icon: string }> = {
  vertical: { label: 'Stack members vertically', icon: '↕' },
  horizontal: { label: 'Line members up horizontally', icon: '↔' },
  grid: { label: 'Arrange members in a grid', icon: '▦' },
}

/** A21: the layout button cycles grid (a new group's layout), vertical line, horizontal line, grid. */
function nextLayout(layout: GroupLayout): GroupLayout {
  if (layout === 'vertical') return 'horizontal'
  if (layout === 'horizontal') return 'grid'
  return 'vertical'
}

/** What a group's head says about its members: how many, their populations, warnings and notes. */
function GroupBadges({ data }: { data: GroupData }) {
  const { memberCount, population, memberWarnings, memberNotes, expanded } = data
  return (
    <>
      <span className="muted small">
        {memberCount} member{memberCount === 1 ? '' : 's'}
      </span>
      {population && (
        <span className="cgroup-share" role="img" aria-label={`Population basis: ${population.title}`} title={population.title}>
          {population.text}
        </span>
      )}
      {memberWarnings.length > 0 && (
        <span
          className="warn-icon"
          role="img"
          aria-label="Members have warnings"
          title={`Warnings on members:\n${memberWarnings.join('\n')}`}
        >
          ⚠
        </span>
      )}
      {!expanded && memberNotes.length > 0 && (
        <span
          className="note-count"
          role="img"
          aria-label={`${memberNotes.length} note${memberNotes.length === 1 ? '' : 's'} on members`}
          title={`Notes on members (expand the group to see them):\n${memberNotes.map(noteTitle).join('\n')}`}
        >
          📌 {memberNotes.length}
        </span>
      )}
    </>
  )
}

/** A group's head buttons: the members' layout and order (when expanded), and expand or collapse. */
function GroupButtons({ data }: { data: GroupData }) {
  const { group, memberCount, expanded, onToggle, onLayout, onOrder } = data
  const next = nextLayout(group.layout)
  const nextLabel = LAYOUT_BUTTON[next]
  return (
    <>
      {expanded && memberCount > 1 && (
        <button
          className="small nodrag"
          aria-label={nextLabel.label}
          title={nextLabel.label}
          onClick={(event) => {
            event.stopPropagation()
            onLayout(group.id, next)
          }}
        >
          {nextLabel.icon}
        </button>
      )}
      {expanded && memberCount > 1 && onOrder && (
        <button
          className="small nodrag"
          aria-label="Order members"
          title="Order members"
          onClick={(event) => {
            event.stopPropagation()
            onOrder(group.id)
          }}
        >
          ⇅
        </button>
      )}
      <button
        className="small nodrag"
        aria-label={expanded ? 'Collapse group' : 'Expand group'}
        onClick={(event) => {
          event.stopPropagation()
          onToggle(group.id)
        }}
      >
        {expanded ? '−' : '+'}
      </button>
    </>
  )
}

/** Below a collapsed group's head: its representative's sketch, its energy, name and step. */
function CollapsedGroup({ data }: { data: GroupData }) {
  const { mode, energy, stepName, representativeLabel, representativeXyz, representativeRotation } = data
  return (
    <>
      {mode === 'structure' && representativeXyz && (
        <MoleculeSketch xyz={representativeXyz} rotation={representativeRotation} width={NODE_WIDTH - 24} height={120} />
      )}
      {energy && <CardEnergyText energy={energy} below={mode === 'structure'} />}
      <div className="cnode-meta">
        <span className="small">
          {representativeLabel ? <>★ {representativeLabel}</> : <em className="muted">no representative</em>}
        </span>
        {stepName && <span className="cnode-step">{stepName}</span>}
      </div>
    </>
  )
}

/** A group of nodes: collapsed to a card, or expanded to a box around its members' cards. */
const GroupBox = memo(function GroupBox({ id, data, selected }: NodeProps<FlowNode<GroupData>>) {
  const { group, colour, ts, expanded } = data
  return (
    <>
    <BuildMark id={id} />
    <div
      className={`cgroup${selected ? ' selected' : ''}${expanded ? ' expanded' : ''}`}
      style={{ ['--branch' as string]: colour }}
      data-testid="canvas-group"
    >
      <SideHandles />
      <div className="cgroup-head">
        <span className="cnode-label">{group.label || <em>Group</em>}</span>
        {ts && (
          <span className="ts-mark" title="Transition states">
            TS
          </span>
        )}
        <GroupBadges data={data} />
        <GroupButtons data={data} />
      </div>
      {!expanded && <CollapsedGroup data={data} />}
    </div>
    </>
  )
})

const SubBox = memo(function SubBox({ id, data, selected }: NodeProps<FlowNode<SubData>>) {
  const { sub, face, mode, expanded, open, onToggle, onOpen } = data
  const name = subName(sub)
  return (
    <>
    <BuildMark id={id} />
    <div
      className={`csub${selected ? ' selected' : ''}${expanded ? ' expanded' : ''}`}
      data-testid="canvas-sub"
      title={sub.notes || undefined}
    >
      <SideHandles />
      <div className="csub-head">
        <Icon name="layers" />
        <span className="cnode-label">{name}</span>
        <button
          className="small nodrag"
          aria-label={expanded ? `Collapse ${name}` : `Expand ${name} here`}
          title={expanded ? 'Collapse' : 'Expand here: show its inside on this canvas'}
          onClick={(event) => {
            event.stopPropagation()
            onToggle(sub.id)
          }}
        >
          {expanded ? '−' : '+'}
        </button>
        {onOpen && (
          <button
            className="small nodrag"
            aria-label={`Open ${name}`}
            title="Open: switch the canvas to its inside (double-click)"
            onClick={(event) => {
              event.stopPropagation()
              onOpen(sub.id)
            }}
          >
            <Icon name="enter" />
          </button>
        )}
      </div>
      {!expanded && mode === 'structure' && (
        <MoleculeSketch xyz={face?.xyz ?? null} rotation={face?.view_rotation ?? null} width={NODE_WIDTH - 24} height={120} />
      )}
      {!expanded && (
        <div className="cnode-meta">
          <span className="small">{contentsText(sub)}</span>
          {open > 0 && (
            <span className="badge warn" title="Nodes and transitions inside with something open (failed, running, planned, a warning, no TS)">
              {open} open
            </span>
          )}
        </div>
      )}
      {!expanded && face && mode !== 'structure' && (
        <div className="csub-face small muted" title="The structure this box shows (its face)">
          {nodeName(face)}
        </div>
      )}
    </div>
    </>
  )
})

const StubNode = memo(function StubNode({ id, data }: NodeProps<FlowNode<StubData>>) {
  return (
    <>
    <BuildMark id={id} />
    <div className="cstub" style={{ ['--branch' as string]: data.colour }} data-testid="canvas-stub" title={`Go to it, ${data.where}`}>
      <SideHandles />
      <div className="cnode-head">
        <span className="cnode-label">{data.label}</span>
        {data.ts && <span className="ts-mark">TS</span>}
      </div>
      <div className="cnode-meta">
        <span className="small">{data.where}</span>
      </div>
    </div>
    </>
  )
})

/**
 * React Flow raises an edge that ends at a node inside a group (an expanded group's member)
 * to that node's level, above the layer where edge labels are drawn. Its label is raised as
 * far, so the energy and the other marks stay on top of the line as on every other edge.
 */
function useEdgeLevel(source: string, target: string): number {
  return useNodesStore((store) => {
    const level = (id: string) => {
      const node = store.nodeLookup.get(id)
      return node?.parentId ? node.internals.z : 0
    }
    return Math.max(level(source), level(target))
  })
}

/** The node cards labels keep clear of: every drawn card, and an expanded group's header. */
function cardRects(nodes: Iterable<InternalNode>): Rect[] {
  const rects: Rect[] = []
  for (const node of nodes) {
    const { width, height } = node.measured
    if (node.hidden || !width || !height) continue
    const { x, y } = node.internals.positionAbsolute
    const open =
      (node.type === 'cgroup' && (node.data as GroupData).expanded) ||
      (node.type === 'csub' && (node.data as SubData).expanded)
    rects.push({ x: Math.round(x), y: Math.round(y), w: Math.round(width), h: Math.round(open ? GROUP_HEADER : height) })
  }
  return rects
}

/**
 * D98: one placer per canvas puts the edge labels clear of one another and of the cards.
 * It is kept by the canvas's nodes store, which every component of one canvas shares.
 */
const placers = new WeakMap<object, LabelPlacer>()
function useLabelPlacer(): LabelPlacer {
  const { nodesStore } = useReactFlowStoreApi()
  let placer = placers.get(nodesStore)
  if (!placer) {
    placer = new LabelPlacer(() => cardRects(nodesStore.getState().nodeLookup.values()))
    placers.set(nodesStore, placer)
  }
  return placer
}

/** Away from the card, for each side an edge can leave or arrive on. */
const OUTWARD: Record<Position, { x: number; y: number }> = {
  [Position.Left]: { x: -1, y: 0 },
  [Position.Right]: { x: 1, y: 0 },
  [Position.Top]: { x: 0, y: -1 },
  [Position.Bottom]: { x: 0, y: 1 },
}
/** How far apart (px) the two ends may sit across their side and still count as lined up. */
const LINED_UP = 40
/** How far the control points reach out: a share of the ends' distance, kept within these px. */
const BOW = { share: 0.3, min: 36, max: 90 }

/**
 * D147: an edge leaving and arriving on the same side of two cards lined up (members of a group
 * stacked in a column or a row) would be a straight line along the cards' sides, hard to see.
 * It bows out from that side instead, a little more the further apart its ends are.
 */
function bowedOut(sx: number, sy: number, tx: number, ty: number, side: Position): Curve | null {
  const out = OUTWARD[side]
  const along = Math.abs(out.x ? ty - sy : tx - sx)
  // How much further out (along the outward direction) the target end sits than the source end.
  const ahead = out.x ? (tx - sx) * out.x : (ty - sy) * out.y
  if (along < 1 || Math.abs(ahead) > LINED_UP) return null
  const reach = Math.min(BOW.max, Math.max(BOW.min, along * BOW.share))
  // Both control points reach the same distance past the end further out, so the bow clears both cards.
  const fromSource = Math.max(0, ahead) + reach
  const fromTarget = Math.max(0, -ahead) + reach
  return [
    { x: sx, y: sy },
    { x: sx + out.x * fromSource, y: sy + out.y * fromSource },
    { x: tx + out.x * fromTarget, y: ty + out.y * fromTarget },
    { x: tx, y: ty },
  ]
}

/**
 * D176: one pill per arrow: ΔX (amber "ΔG‡" when the arrow ends at a TS), the W-BALANCE warning
 * as a small "!" badge and "no TS" (D53) as an italic tag inside it; its outline is the
 * transition's status (solid done, dashed planned), which is also its tooltip and spoken name.
 * With none of these shown it is a small empty pill, where the status dot used to be.
 */
function EdgePill({ data }: { data: TransitionData }) {
  const { energy, warnings, direct, status } = data
  const empty = !energy && !warnings.length && !direct
  return (
    <span
      className={`edge-pill status-${status}${energy?.barrier ? ' barrier' : ''}${empty ? ' empty' : ''}`}
      title={`Transition: ${STATUS_LABEL[status] ?? status}`}
    >
      {energy && (
        <span className={`edge-energy${energy.value === null ? ' na' : ''}`} title={energy.title}>
          <span className="edge-energy-type">{energy.type}</span> {energy.value ?? 'n/a'}
        </span>
      )}
      {direct && (
        <span className="no-ts" title="Neither end is a transition-state node (D53)">
          no TS
        </span>
      )}
      {warnings.length > 0 && (
        <span className="warn-badge" role="img" aria-label="Does not balance" title={warnings.join('\n')}>
          !
        </span>
      )}
      <span className="visually-hidden">{STATUS_LABEL[status] ?? status}</span>
    </span>
  )
}

type Point = { x: number; y: number }

/** An edge that skips a column (e.g. a direct connection past a TS) arcs over the nodes in
 * between instead of running behind them. */
function arcedOver({ sourceX, sourceY, targetX, targetY }: EdgeProps) {
  const dx = targetX - sourceX
  const lift = Math.min(160, Math.abs(dx) * 0.25)
  const control1 = [sourceX + dx * 0.3, sourceY - lift]
  const control2 = [targetX - dx * 0.3, targetY - lift]
  return {
    path: `M ${sourceX},${sourceY} C ${control1[0]},${control1[1]} ${control2[0]},${control2[1]} ${targetX},${targetY}`,
    middle: { x: (sourceX + 3 * control1[0] + 3 * control2[0] + targetX) / 8, y: (sourceY + 3 * control1[1] + 3 * control2[1] + targetY) / 8 },
  }
}

/** The line an edge is drawn along, and where its label goes before the placer has moved it. */
function edgeLine(props: EdgeProps): { path: string; middle: Point } {
  const { sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition } = props
  const bowed =
    sourcePosition === targetPosition ? bowedOut(sourceX, sourceY, targetX, targetY, sourcePosition) : null
  if (bowed) {
    const [, control1, control2] = bowed
    return {
      path: `M ${sourceX},${sourceY} C ${control1.x},${control1.y} ${control2.x},${control2.y} ${targetX},${targetY}`,
      middle: pointAt(bowed, 0.5),
    }
  }
  const sideways = sourcePosition === Position.Right && targetPosition === Position.Left
  if (sideways && Math.abs(targetX - sourceX) > 200 && Math.abs(targetY - sourceY) < 60) return arcedOver(props)
  const [path, x, y] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition })
  return { path, middle: { x, y } }
}

/** Where the placer has put an edge's label, and the ref the label needs to be measured. */
function useLabelPlacement(id: string, path: string) {
  const placer = useLabelPlacer()
  const labelRef = useRef<HTMLDivElement>(null)
  const placement = useSyncExternalStore(placer.subscribe, () => placer.get(id))
  // Hand the line and the label's size to the placer after every render; it places again
  // only when something changed.
  useLayoutEffect(() => {
    const curve = curveOf(path)
    if (!curve || !labelRef.current) return
    placer.set({ id, curve, w: labelRef.current.offsetWidth, h: labelRef.current.offsetHeight })
  })
  useEffect(() => () => placer.remove(id), [placer, id])
  return { labelRef, placement }
}

/** An edge's label: the pill, then a proposal's badge, the parallel-edge count, the free species
 * and the scan path chip. */
function EdgeLabelContents({ data }: { data: TransitionData }) {
  const onPaths = useContext(PathChipClick)
  const onProposal = useContext(ProposalClick)
  return (
    <>
      <EdgePill data={data} />
      {data.proposal && (
        <button
          className={`chip proposal proposal-${data.proposal.confidence} nodrag nopan`}
          title={`Proposed by Claude, ${data.proposal.confidence} confidence: review it`}
          aria-label={`Review the proposed edge (${data.proposal.confidence} confidence)`}
          onClick={(event) => {
            event.stopPropagation()
            onProposal?.(data.proposal!.id)
          }}
        >
          {data.proposal.confidence}
        </button>
      )}
      {data.ids.length > 1 && (
        <span className="edge-count" title="Parallel transitions between these two boxes; filter by branch to see each">
          {data.ids.length} edges
        </span>
      )}
      {data.species.map((species) => (
        <span key={species.text} className={`chip species-${species.direction}`} title={species.title}>
          {species.text}
        </span>
      ))}
      {data.paths && (
        <button
          className={`chip scan-path-chip nodrag nopan${data.paths.missed ? ' missed' : ''}`}
          title={data.paths.title}
          onClick={(event) => {
            event.stopPropagation()
            onPaths?.(data.ids[0])
          }}
        >
          {data.paths.missed && (
            <span role="img" aria-label="Did not reach end">
              ⚠{' '}
            </span>
          )}
          {data.paths.text}
        </button>
      )}
    </>
  )
}

/** An arrow between two boxes: its line, and its label kept clear of other labels and cards. */
function TransitionEdge(props: EdgeProps<Edge<TransitionData>>) {
  const { id, source, target, data, markerEnd, selected } = props
  const level = useEdgeLevel(source, target)
  const { path, middle } = edgeLine(props)
  const { labelRef, placement } = useLabelPlacement(id, path)
  if (!data) return null
  const { x: labelX, y: labelY } = placement ?? middle
  // A label moved off its line is tied to it by a thin leader.
  const leader = placement && leaderEnd(placement.anchor, placement, placement.w, placement.h)
  // D53: a direct connection is dotted with a "no TS" marker; P9: between branches dashed.
  let dash: string | undefined
  if (data.direct) dash = '2 5'
  else if (data.crossBranch) dash = '9 5'
  return (
    <>
      <BuildLine ids={data.ids} path={path} />
      <BaseEdge
        id={id}
        path={path}
        markerEnd={markerEnd}
        style={{
          stroke: data.colour,
          strokeWidth: selected ? 3 : 2,
          strokeDasharray: dash,
          opacity: data.faded ? 0.35 : 1,
        }}
      />
      {placement && leader && (
        <path
          className="edge-leader"
          d={`M ${placement.anchor.x},${placement.anchor.y} L ${leader.x},${leader.y}`}
          style={{ stroke: data.colour, opacity: data.faded ? 0.35 : 0.8 }}
        />
      )}
      <EdgeLabelRenderer>
        <div
          ref={labelRef}
          className={`edge-label${data.faded ? ' faded' : ''}`}
          data-edge={id}
          style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`, zIndex: level || undefined }}
        >
          <EdgeLabelContents data={data} />
        </div>
      </EdgeLabelRenderer>
    </>
  )
}

const nodeTypes = { structure: StructureNode, cgroup: GroupBox, csub: SubBox, stub: StubNode }
const edgeTypes = { transition: TransitionEdge }
// Props of ReactFlow that never change, made once: React Flow copies some into its store, and
// redraws parts, whenever one is a new object.
const MULTI_SELECT_KEYS = ['Meta', 'Control', 'Shift']
// React Flow 13 reads a bare number as pixels; 6.5% is the old 0.15 (0.15 / 2.3 of each side).
const FIT_VIEW = { maxZoom: 1.2, padding: '6.5%' } as const
const PRO_OPTIONS = { hideAttribution: true }
const MINIMAP_SIZE = { width: 150, height: 100 }
const minimapColour = (card: FlowNode) => (card.data as { colour?: string }).colour ?? NO_BRANCH
// A connection must join two different boxes.
const isValidConnection = (connection: Connection | Edge) => connection.source !== connection.target

/** The sides a new or moved connection uses (D76); a handle without one is left to the default. */
function sides(connection: Connection): TransitionSides {
  return {
    ...(isSide(connection.sourceHandle) ? { source_side: connection.sourceHandle } : {}),
    ...(isSide(connection.targetHandle) ? { target_side: connection.targetHandle } : {}),
  }
}

/** What a click or right-click on a drawn box selects. */
function kindOf(node: FlowNode): 'node' | 'group' | 'sub' {
  if (node.type === 'cgroup') return 'group'
  return node.type === 'csub' ? 'sub' : 'node'
}

/** Whether the drawn copy `drawn` of a node is `node` with only its measured size added. */
function sameButMeasured(drawn: FlowNode, node: FlowNode): boolean {
  const keys = Object.keys(node) as (keyof FlowNode)[]
  const drawnKeys = Object.keys(drawn).filter((key) => key !== 'measured')
  return drawnKeys.length === keys.length && keys.every((key) => key === 'measured' || drawn[key] === node[key])
}

// ---- Building the cards ----

/** What the cards and arrows are drawn from. */
type DrawInput = {
  data: CanvasData
  mode: ViewMode
  filters: Filters
  expanded: Set<string>
  /** The sub-investigation whose canvas is open; null for the main canvas. */
  canvasId: string | null
  /** The energies the cards show; null while they show none. */
  nodeEnergySource: CanvasEnergy | null
  populations: NonNullable<CanvasEnergy['view']>['populations'] | undefined
  colours: Map<string, string>
  stepNames: Map<string, string>
  notesByNode: Map<string, Note[]>
  noteActions: NoteActions
  toggleGroup: GroupData['onToggle']
  groupLayout: GroupData['onLayout']
  groupOrder: GroupData['onOrder']
  openSub: SubData['onOpen']
}

/** A record outside the open sub-investigation, which an edge may need as a stub at the rim. */
type OutsideRecord = { label: string; canvas: string | null; ts: boolean; colour: string }

/** The canvas as it is being built: the input, what is to be shown, and where each record ends up. */
type Drawing = DrawInput &
  ReturnType<typeof filterRules> &
  ReturnType<typeof boxesOnCanvas> &
  ReturnType<typeof frameOpenBoxes> & {
    nodesById: Map<string, Node>
    cards: FlowNode[]
    /** Where each record is drawn: itself, its collapsed group, the closed box holding it (D193),
     * or a stub at the rim when it is outside the open sub-investigation. */
    drawnAs: Map<string, string>
    outside: Map<string, OutsideRecord>
  }

function branchColour(colours: Map<string, string>, branchId: string | null): string {
  return branchId ? (colours.get(branchId) ?? NO_BRANCH) : NO_BRANCH
}

/** A21: how many columns an expanded group's members take: a grid (the default), one column or
 * one row. */
function gridColumns(layout: GroupLayout, count: number): number {
  if (layout === 'vertical') return 1
  if (layout === 'horizontal') return count
  return Math.ceil(Math.sqrt(count))
}

/** What the filters leave of the canvas. */
function filterRules(data: CanvasData, filters: Filters) {
  const hiddenBranches = new Set(filters.branches)
  const hiddenStatuses = new Set(filters.statuses)
  const hiddenSteps = new Set(filters.steps)
  // D264b: "To review" shows only Claude's open proposals and the nodes and groups they join.
  const reviewEnds = filters.review
    ? new Set(
        data.transitions
          .filter((transition) => transition.review === 'open')
          .flatMap((transition) => [transition.source_id, transition.target_id]),
      )
    : null
  const edgeShown = (transition: Transition) =>
    !hiddenStatuses.has(transition.status) && (!reviewEnds || transition.review === 'open')
  const nodeShown = (node: Node) =>
    !hiddenBranches.has(node.branch_id ?? 'none') &&
    !hiddenStatuses.has(node.status) &&
    !hiddenSteps.has(stepOf(node, data.groups) ?? 'none') &&
    (!reviewEnds || reviewEnds.has(node.id) || (!!node.group_id && reviewEnds.has(node.group_id)))
  const groupShown = (group: Group) => {
    const branches = [...group.incoming_branch_ids, ...(group.outgoing_branch_id ? [group.outgoing_branch_id] : [])]
    const branchOk = branches.length
      ? branches.some((branch) => !hiddenBranches.has(branch))
      : !hiddenBranches.has('none')
    const reviewOk =
      !reviewEnds ||
      reviewEnds.has(group.id) ||
      data.nodes.some((node) => node.group_id === group.id && reviewEnds.has(node.id))
    return branchOk && !hiddenSteps.has(group.step_id ?? 'none') && reviewOk
  }
  return { hiddenBranches, hiddenSteps, edgeShown, nodeShown, groupShown }
}

/** D193: the sub-investigation boxes on the open canvas. One the filters leave nothing in is
 * hidden (A128); an empty one stays. */
function boxesOnCanvas({ data, canvasId, expanded }: DrawInput, nodeShown: (node: Node) => boolean) {
  const subs = subsOf(data)
  const holding = new Map<string, { any: boolean; shown: boolean }>()
  for (const node of data.nodes) {
    if (!node.canvas_id) continue
    for (const box of chainOf(subs, node.canvas_id)) {
      const found = holding.get(box.id) ?? { any: false, shown: false }
      found.any = true
      found.shown ||= nodeShown(node)
      holding.set(box.id, found)
    }
  }
  const boxShown = (sub: SubInvestigation) => {
    const found = holding.get(sub.id)
    return !found?.any || found.shown
  }
  const shownSubs = subs.filter((sub) => chainOf(subs, sub.id).every(boxShown))
  const visible = visibleCanvases(shownSubs, canvasId, expanded)
  const drawnBoxes = new Set(
    shownSubs.filter((sub) => visible.has(sub.parent_id)).map((sub) => sub.id),
  )
  return { subs, shownSubs, visible, drawnBoxes }
}

type Size = { w: number; h: number }

/** How big a group is taken to be when the box around it is sized. */
function groupSize(group: Group, { mode, expanded, data }: DrawInput): Size {
  if (!expanded.has(group.id)) return { w: NODE_WIDTH + 4, h: CARD_HEIGHT[mode] }
  const cell = memberCell(mode, data.nodes.filter((node) => node.group_id === group.id))
  const count = Math.max(1, group.member_ids.length)
  const columns = gridColumns(group.layout, count)
  return { w: columns * cell.w + 16, h: GROUP_HEADER + Math.ceil(count / columns) * cell.h + 8 }
}

/** The places and sizes of what is directly inside an expanded box, in the box's own layout. */
function boxContents(
  box: SubInvestigation,
  input: DrawInput,
  { shownSubs }: ReturnType<typeof boxesOnCanvas>,
  nodeShown: (node: Node) => boolean,
  sizes: Map<string, Size>,
) {
  const cardHeight = CARD_HEIGHT[input.mode]
  return [
    ...input.data.nodes
      .filter((node) => (node.canvas_id ?? null) === box.id && !node.group_id && !node.on_edge && nodeShown(node))
      .map((node) => ({ x: node.pos_x, y: node.pos_y, w: NODE_WIDTH, h: cardHeightOf(input.mode, node) })),
    ...input.data.groups
      .filter((group) => (group.canvas_id ?? null) === box.id)
      .map((group) => ({ x: group.pos_x, y: group.pos_y, ...groupSize(group, input) })),
    ...shownSubs
      .filter((sub) => sub.parent_id === box.id)
      .map((sub) => ({ x: sub.pos_x, y: sub.pos_y, ...(sizes.get(sub.id) ?? { w: NODE_WIDTH, h: cardHeight + 20 }) })),
  ]
}

/** D193: an expanded box frames its inside at the inside's own layout: each card keeps its
 * place relative to the others, the box sized round them, innermost boxes first. */
function frameOpenBoxes(input: DrawInput, boxes: ReturnType<typeof boxesOnCanvas>, nodeShown: (node: Node) => boolean) {
  const { subs, shownSubs, visible, drawnBoxes } = boxes
  const sizes = new Map<string, Size>()
  const origins = new Map<string, Point>()
  const openBoxes = shownSubs
    .filter((sub) => drawnBoxes.has(sub.id) && visible.has(sub.id))
    .sort((a, b) => chainOf(subs, b.id).length - chainOf(subs, a.id).length)
  for (const box of openBoxes) {
    const items = boxContents(box, input, boxes, nodeShown, sizes)
    if (!items.length) {
      origins.set(box.id, { x: 0, y: 0 })
      sizes.set(box.id, { w: NODE_WIDTH + 2 * SUB_PAD, h: SUB_HEADER + SUB_PAD + 40 })
      continue
    }
    const x0 = Math.min(...items.map((item) => item.x))
    const y0 = Math.min(...items.map((item) => item.y))
    const x1 = Math.max(...items.map((item) => item.x + item.w))
    const y1 = Math.max(...items.map((item) => item.y + item.h))
    origins.set(box.id, { x: x0 - SUB_PAD, y: y0 - SUB_HEADER })
    sizes.set(box.id, { w: Math.max(240, x1 - x0 + 2 * SUB_PAD), h: y1 - y0 + SUB_HEADER + SUB_PAD })
  }
  return { sizes, origins }
}

/** Where a card on canvas `on` goes: at its own place on the open canvas, or inside its
 * expanded box. */
function placedAt({ canvasId, origins }: Drawing, on: string | null | undefined, x: number, y: number) {
  const box = on ?? null
  if (box === canvasId || box === null) return { position: { x, y } }
  const origin = origins.get(box) ?? { x: 0, y: 0 }
  return { position: { x: x - origin.x, y: y - origin.y }, parentId: box, expandParent: true }
}

/** Whether what is on canvas `on` gets cards of its own. If not, notes where each of its
 * records went: drawn by a closed box, outside the open canvas, or hidden with its box. */
function drawsItself(
  drawing: Drawing,
  on: string | null | undefined,
  records: { id: string; label: string; ts: boolean; colour: string }[],
): boolean {
  const { subs, visible, drawnBoxes, drawnAs, outside } = drawing
  const place = placeOf(subs, visible, on ?? null)
  if (place.kind === 'self') return true
  for (const record of records)
    if (place.kind === 'box' && drawnBoxes.has(place.id)) drawnAs.set(record.id, place.id)
    else if (place.kind === 'outside')
      outside.set(record.id, { label: record.label, canvas: on ?? null, ts: record.ts, colour: record.colour })
  return false
}

/** D193: the sub-investigation boxes, outer ones first: React Flow needs a parent before the
 * cards in it. */
function addSubCards(drawing: Drawing) {
  const { data, mode, subs, shownSubs, drawnBoxes, visible, sizes, nodesById } = drawing
  for (const sub of shownSubs
    .filter((box) => drawnBoxes.has(box.id))
    .sort((a, b) => chainOf(subs, a.id).length - chainOf(subs, b.id).length)) {
    const open = visible.has(sub.id)
    drawing.drawnAs.set(sub.id, sub.id)
    drawing.cards.push({
      id: sub.id,
      type: 'csub',
      ...placedAt(drawing, sub.parent_id, sub.pos_x, sub.pos_y),
      ariaLabel: `Sub-investigation ${subName(sub)}`,
      selected: false,
      style: open ? { width: sizes.get(sub.id)?.w, height: sizes.get(sub.id)?.h } : undefined,
      data: {
        sub,
        face: sub.face_id ? (nodesById.get(sub.face_id) ?? null) : null,
        mode,
        expanded: open,
        open: openInside(data, sub.id),
        onToggle: drawing.toggleGroup,
        onOpen: drawing.openSub,
      } satisfies SubData,
    })
  }
}

/** What every structure card has, wherever it is drawn. */
function structureCard(drawing: Drawing, node: Node) {
  const notes = drawing.notesByNode.get(node.id) ?? NO_NOTES
  return {
    id: node.id,
    type: 'structure',
    className: notes.length ? 'has-notes' : undefined,
    // D87: its notes, floating ones too, are drawn over the cards around it.
    zIndex: notes.length ? 1 : undefined,
    ariaLabel: `Node ${nodeName(node)}`,
    selected: false,
  }
}

/** The data of a structure card that is neither a representative nor standing for a group. */
function structureData(drawing: Drawing, node: Node): StructureData {
  const step = stepOf(node, drawing.data.groups)
  return {
    node,
    colour: branchColour(drawing.colours, node.branch_id),
    stepName: step ? (drawing.stepNames.get(step) ?? null) : null,
    mode: drawing.mode,
    faded: FADED_STATUSES.has(node.status),
    representative: false,
    // D43, D72: ΔX from the reference node.
    energy: cardEnergy(drawing.nodeEnergySource, node.id),
    notes: drawing.notesByNode.get(node.id) ?? NO_NOTES,
    noteActions: drawing.noteActions,
  }
}

/** The outgoing branch's colour, or the members' when they share one branch. */
function groupColour(colours: Map<string, string>, group: Group, shown: Node[]): string {
  if (group.outgoing_branch_id) return branchColour(colours, group.outgoing_branch_id)
  const memberBranches = new Set(shown.map((member) => member.branch_id))
  return memberBranches.size === 1 ? branchColour(colours, shown[0].branch_id) : NO_BRANCH
}

/** The population % of a group's members, when the group shows them. */
function populationOf({ populations }: Drawing, group: Group) {
  if (!group.show_populations) return undefined
  return populations ? populations[group.id] : undefined
}

/** The card of a group itself: collapsed, or the box its members are drawn in. */
function addGroupCard(drawing: Drawing, group: Group, members: Node[], shown: Node[]) {
  const { mode, nodesById, notesByNode } = drawing
  const cell = memberCell(mode, shown)
  const open = drawing.expanded.has(group.id)
  const count = Math.max(1, shown.length)
  const columns = gridColumns(group.layout, count)
  const rows = Math.ceil(count / columns)
  const representative = group.representative_id ? nodesById.get(group.representative_id) : undefined
  const population = populationOf(drawing, group)
  drawing.cards.push({
    id: group.id,
    type: 'cgroup',
    ...placedAt(drawing, group.canvas_id, group.pos_x, group.pos_y),
    ariaLabel: `Group ${group.label || ''}`.trim(),
    selected: false,
    style: open ? { width: columns * cell.w + 16, height: GROUP_HEADER + rows * cell.h + 8 } : undefined,
    data: {
      group,
      colour: groupColour(drawing.colours, group, shown),
      stepName: group.step_id ? (drawing.stepNames.get(group.step_id) ?? null) : null,
      memberCount: members.length,
      representativeLabel: representative ? nodeName(representative) : null,
      representativeXyz: representative?.xyz ?? null,
      representativeRotation: representative?.view_rotation ?? null,
      mode,
      // A25: a group of transition states is marked like one.
      ts: members.length > 0 && members.every((member) => member.role === 'transition_state'),
      expanded: open,
      onToggle: drawing.toggleGroup,
      onLayout: drawing.groupLayout,
      onOrder: drawing.groupOrder,
      energy: cardEnergy(drawing.nodeEnergySource, group.id),
      memberNotes: members.flatMap((member) => notesByNode.get(member.id) ?? NO_NOTES),
      memberWarnings: members.flatMap((member) =>
        member.warnings.map((warning) => `${nodeName(member)}: ${warning.code}: ${warning.message}`),
      ),
      population: population ? populationSummary(population) : null,
    } satisfies GroupData,
  })
}

/** The cards of an expanded group's members, in their grid inside it. A collapsed group stands
 * for them. */
function addMemberCards(drawing: Drawing, group: Group, shown: Node[]) {
  const open = drawing.expanded.has(group.id)
  const cell = memberCell(drawing.mode, shown)
  const columns = gridColumns(group.layout, Math.max(1, shown.length))
  shown.forEach((member, index) => {
    if (!open) {
      drawing.drawnAs.set(member.id, group.id)
      return
    }
    drawing.drawnAs.set(member.id, member.id)
    const population = populationOf(drawing, group)
    drawing.cards.push({
      ...structureCard(drawing, member),
      parentId: group.id,
      extent: 'parent',
      draggable: false,
      position: { x: 8 + (index % columns) * cell.w, y: GROUP_HEADER + Math.floor(index / columns) * cell.h },
      data: {
        ...structureData(drawing, member),
        representative: group.representative_id === member.id,
        share: population ? memberShare(population, member.id) : null,
      } satisfies StructureData,
    })
  })
}

/** A23: the one member the filters leave of a group, drawn as that node in the group's place. */
function addStandInCard(drawing: Drawing, group: Group, only: Node) {
  drawing.drawnAs.set(group.id, only.id)
  drawing.drawnAs.set(only.id, only.id)
  drawing.cards.push({
    ...structureCard(drawing, only),
    ...placedAt(drawing, group.canvas_id, group.pos_x, group.pos_y),
    data: { ...structureData(drawing, only), standsFor: group.id } satisfies StructureData,
  })
}

/** D66: a group's cards. Members keep their branch, so the filters apply to each member. A group
 * with none left is hidden; one left with a single member is drawn as that node (A23). */
function addGroup(drawing: Drawing, group: Group) {
  const members = group.member_ids.map((id) => drawing.nodesById.get(id)).filter((node): node is Node => !!node)
  const shown = members.filter(drawing.nodeShown)
  if (drawing.hiddenSteps.has(group.step_id ?? 'none')) return
  const colour = branchColour(drawing.colours, group.outgoing_branch_id ?? shown[0]?.branch_id ?? null)
  const records = [
    { id: group.id, label: group.label || 'Group', ts: false, colour },
    ...shown.map((member) => ({
      id: member.id,
      label: nodeName(member),
      ts: member.role === 'transition_state',
      colour: branchColour(drawing.colours, member.branch_id),
    })),
  ]
  if (!drawsItself(drawing, group.canvas_id, records)) return
  // A reconnection stays while its outgoing branch is shown, as the start of that branch.
  const starts = group.outgoing_branch_id !== null && !drawing.hiddenBranches.has(group.outgoing_branch_id)
  if (members.length ? shown.length === 0 && !starts : !drawing.groupShown(group)) return
  if (shown.length === 1 && members.length > 1) {
    addStandInCard(drawing, group, shown[0])
    return
  }
  addGroupCard(drawing, group, members, shown)
  drawing.drawnAs.set(group.id, group.id)
  addMemberCards(drawing, group, shown)
}

/** The cards of the nodes in no group. */
function addNodeCards(drawing: Drawing) {
  for (const node of drawing.data.nodes) {
    // D121: a scan path shown on its edge only is drawn as the edge's chip.
    if (node.group_id || !drawing.nodeShown(node) || node.on_edge) continue
    const record = {
      id: node.id,
      label: nodeName(node),
      ts: node.role === 'transition_state',
      colour: branchColour(drawing.colours, node.branch_id),
    }
    if (!drawsItself(drawing, node.canvas_id, [record])) continue
    drawing.drawnAs.set(node.id, node.id)
    drawing.cards.push({
      ...structureCard(drawing, node),
      ...placedAt(drawing, node.canvas_id, node.pos_x, node.pos_y),
      data: structureData(drawing, node) satisfies StructureData,
    })
  }
}

/** The left and right edges and the top of the cards drawn directly on the open canvas. */
function canvasExtent(cards: FlowNode[]) {
  const top = cards.filter((card) => !card.parentId)
  const width = (card: FlowNode) => (typeof card.style?.width === 'number' ? card.style.width : NODE_WIDTH)
  return {
    x0: top.length ? Math.min(...top.map((card) => card.position.x)) : 0,
    x1: top.length ? Math.max(...top.map((card) => card.position.x + width(card))) : NODE_WIDTH,
    y0: top.length ? Math.min(...top.map((card) => card.position.y)) : 0,
  }
}

/** Which side of the canvas each needed stub goes on, and the height of the box it joins. */
function stubPlaces(drawing: Drawing, y0: number) {
  const { data, mode, cards, drawnAs, outside } = drawing
  const byId = new Map(cards.map((card) => [card.id, card]))
  // How far down the canvas a drawn card or box is (a member is placed in its group, a group
  // in an expanded box), and its middle.
  const down = (card: FlowNode | undefined): number =>
    card ? card.position.y + (card.parentId ? down(byId.get(card.parentId)) : 0) : y0
  const middle = (id: string) => {
    const card = byId.get(id)
    return down(card) + (typeof card?.style?.height === 'number' ? card.style.height : CARD_HEIGHT[mode]) / 2
  }
  const places = new Map<string, { side: 'left' | 'right'; at: number }>()
  for (const transition of data.transitions) {
    if (!drawing.edgeShown(transition)) continue
    const { source_id: source, target_id: target } = transition
    if (outside.has(source) && drawnAs.has(target))
      places.set(source, { side: 'left', at: middle(drawnAs.get(target)!) })
    else if (outside.has(target) && drawnAs.has(source) && !places.has(target))
      places.set(target, { side: 'right', at: middle(drawnAs.get(source)!) })
  }
  return places
}

/** D193: a neighbour outside the open sub-investigation that a crossing edge joins is a faded
 * stub at the rim: left of everything for an edge coming in, right for one going out. D211:
 * each stub sits level with the box it joins, pushed down only as far as the stub above it
 * needs, so its arrow runs across to its box instead of over the whole canvas. */
function addStubs(drawing: Drawing) {
  if (!drawing.outside.size) return
  const { x0, x1, y0 } = canvasExtent(drawing.cards)
  const next = { left: -Infinity, right: -Infinity }
  for (const [id, { side, at }] of [...stubPlaces(drawing, y0)].sort((a, b) => a[1].at - b[1].at)) {
    const record = drawing.outside.get(id)!
    const stub = `stub:${id}`
    drawing.drawnAs.set(id, stub)
    const y = Math.max(Math.round(at - STUB_HEIGHT / 2), next[side])
    next[side] = y + STUB_GAP.y
    drawing.cards.push({
      id: stub,
      type: 'stub',
      position: { x: side === 'left' ? x0 - STUB_GAP.x : x1 + STUB_GAP.x - NODE_WIDTH, y },
      draggable: false,
      connectable: false,
      ariaLabel: `Outside: ${record.label}`,
      data: {
        label: record.label,
        where: `in ${canvasName(drawing.subs, record.canvas)}`,
        ts: record.ts,
        colour: record.colour,
      } satisfies StubData,
    })
  }
}

// ---- Building the arrows ----

/** What is looked up while the arrows are built. */
type EdgeLookups = {
  drawing: Drawing
  groupsById: Map<string, Group>
  cardsById: Map<string, FlowNode>
}

/** D176: whether a transition into `id` ends at a transition state, by the role the app knows,
 * not where the card sits: a TS node, or a group standing for a TS representative (D111), as
 * the "no TS" rule (D53) counts them. */
function isTs({ drawing, groupsById }: EdgeLookups, id: string): boolean {
  const node = drawing.nodesById.get(id)
  if (node) return node.role === 'transition_state'
  const representative = groupsById.get(id)?.representative_id
  return !!representative && drawing.nodesById.get(representative)?.role === 'transition_state'
}

/** D212: where a drawn card or box is on the canvas (a member is placed in its group, a group in
 * an expanded box), for the arrows to rim stubs. */
function drawnAt(cardsById: Map<string, FlowNode>, id: string): Point {
  const card = cardsById.get(id)
  if (!card) return { x: 0, y: 0 }
  const parent = card.parentId ? drawnAt(cardsById, card.parentId) : { x: 0, y: 0 }
  return { x: parent.x + card.position.x, y: parent.y + card.position.y }
}

/** The rectangle a drawn card or box takes on the canvas. */
function drawnRect({ drawing, cardsById }: EdgeLookups, id: string): Rect {
  const card = cardsById.get(id)
  const size = (value: unknown, fallback: number) => (typeof value === 'number' ? value : fallback)
  return {
    ...drawnAt(cardsById, id),
    w: size(card?.style?.width, NODE_WIDTH),
    h: size(card?.style?.height, card?.type === 'stub' ? STUB_HEIGHT : CARD_HEIGHT[drawing.mode]),
  }
}

/** An edge takes its source's branch colour; from a group, its outgoing branch. */
function edgeColour({ drawing, groupsById }: EdgeLookups, transition: Transition): string {
  const sourceNode = drawing.nodesById.get(transition.source_id)
  return sourceNode
    ? branchColour(drawing.colours, sourceNode.branch_id ?? drawing.nodesById.get(transition.target_id)?.branch_id ?? null)
    : branchColour(drawing.colours, groupsById.get(transition.source_id)?.outgoing_branch_id ?? null)
}

const arrowHead = (colour: string) => ({ type: MarkerType.ArrowClosed, color: colour, width: 16, height: 16 })

/** An open proposal of Claude's on a transition, for the badge. */
function proposalOf(transition: Transition): TransitionData['proposal'] {
  return transition.review === 'open' ? { id: transition.id, confidence: transition.confidence ?? 'low' } : null
}

const warningTexts = (transition: Transition) =>
  transition.warnings.map((warning) => `${warning.code}: ${warning.message}`)

/** The line drawn for a transition between the boxes `source` and `target`. */
function newEdge(lookups: EdgeLookups, transition: Transition, source: string, target: string): Edge<TransitionData> {
  // D212: an arrow to or from a rim stub leaves and arrives on the sides that face each other,
  // whatever sides the transition keeps for the canvas it is drawn on in full (D76).
  const facing =
    source.startsWith('stub:') || target.startsWith('stub:')
      ? facingSides(drawnRect(lookups, source), drawnRect(lookups, target))
      : null
  const colour = edgeColour(lookups, transition)
  return {
    id: transition.id,
    source,
    target,
    // D76, A24: a line standing for several transitions uses the first one's sides.
    sourceHandle: facing?.source_side ?? transition.source_side,
    targetHandle: facing?.target_side ?? transition.target_side,
    type: 'transition',
    ariaLabel: `Transition${transition.direct ? ' (no TS)' : ''}`,
    selected: false,
    markerEnd: arrowHead(colour),
    data: {
      ids: [transition.id],
      representative: null,
      colour,
      direct: transition.direct,
      crossBranch: transition.cross_branch,
      status: transition.status,
      faded: FADED_STATUSES.has(transition.status),
      energy: null,
      intoTs: isTs(lookups, transition.target_id) ? [transition.id] : [],
      species: speciesChips(transition),
      warnings: warningTexts(transition),
      scanPaths: [...(transition.scan_paths ?? [])],
      paths: null,
      proposal: proposalOf(transition),
    },
  }
}

/** A24: adds one more transition to a line that already stands for another between the same boxes. */
function mergeIntoEdge(lookups: EdgeLookups, edge: Edge<TransitionData>, transition: Transition) {
  const merged = edge.data!
  merged.ids.push(transition.id)
  if (isTs(lookups, transition.target_id)) merged.intoTs.push(transition.id)
  merged.colour = merged.colour === edgeColour(lookups, transition) ? merged.colour : NO_BRANCH
  merged.direct &&= transition.direct
  merged.crossBranch &&= transition.cross_branch
  merged.faded &&= FADED_STATUSES.has(transition.status)
  for (const chip of speciesChips(transition))
    if (!merged.species.some((listed) => listed.text === chip.text)) merged.species.push(chip)
  merged.scanPaths.push(...(transition.scan_paths ?? []))
  if (transition.review === 'open') merged.proposal ??= proposalOf(transition)
  merged.warnings.push(...warningTexts(transition))
  edge.ariaLabel = `${merged.ids.length} transitions`
  edge.markerEnd = arrowHead(merged.colour)
}

/** D70: a line standing for several transitions shows the energy of the one between the
 * representatives: at each end that is a collapsed group, the transition must start or end at
 * the group's representative (or at the group itself). None such: no energy. */
function chooseRepresentatives({ drawing, groupsById }: EdgeLookups, edges: Edge<TransitionData>[]) {
  const transitionsById = new Map(drawing.data.transitions.map((transition) => [transition.id, transition]))
  const atRepresentative = (end: string, box: string) => {
    // D193: a sub-investigation's box has no energy (Q59), so neither has a line it merges.
    if (drawing.subs.some((sub) => sub.id === box) || box.startsWith('stub:')) return false
    const group = groupsById.get(box)
    return !group || end === box || (group.representative_id !== null && group.representative_id === end)
  }
  for (const edge of edges) {
    if (!edge.data || edge.data.ids.length < 2) continue
    edge.data.representative =
      edge.data.ids.find((id) => {
        const transition = transitionsById.get(id)
        return (
          !!transition &&
          atRepresentative(transition.source_id, edge.source) &&
          atRepresentative(transition.target_id, edge.target)
        )
      }) ?? null
  }
}

/** The arrows between the drawn boxes. */
function drawEdges(drawing: Drawing): Edge<TransitionData>[] {
  const lookups: EdgeLookups = {
    drawing,
    groupsById: new Map(drawing.data.groups.map((group) => [group.id, group])),
    cardsById: new Map(drawing.cards.map((card) => [card.id, card])),
  }
  const edges: Edge<TransitionData>[] = []
  // A24: edges joining the same two drawn boxes (e.g. one per conformer between two
  // collapsed groups) are drawn as one line.
  const between = new Map<string, Edge<TransitionData>>()
  for (const transition of drawing.data.transitions) {
    if (!drawing.edgeShown(transition)) continue
    const source = drawing.drawnAs.get(transition.source_id)
    const target = drawing.drawnAs.get(transition.target_id)
    if (!source || !target || source === target) continue
    const same = between.get(`${source}>${target}`)
    if (same?.data) {
      mergeIntoEdge(lookups, same, transition)
      continue
    }
    const drawn = newEdge(lookups, transition, source, target)
    between.set(`${source}>${target}`, drawn)
    edges.push(drawn)
  }
  chooseRepresentatives(lookups, edges)
  return edges
}

/** The cards and arrows of the open canvas, without the selection and the edge energies. */
function drawCanvas(input: DrawInput) {
  const rules = filterRules(input.data, input.filters)
  const boxes = boxesOnCanvas(input, rules.nodeShown)
  const drawing: Drawing = {
    ...input,
    ...rules,
    ...boxes,
    ...frameOpenBoxes(input, boxes, rules.nodeShown),
    nodesById: new Map(input.data.nodes.map((node) => [node.id, node])),
    cards: [],
    drawnAs: new Map(),
    outside: new Map(),
  }
  addSubCards(drawing)
  for (const group of input.data.groups) addGroup(drawing, group)
  addNodeCards(drawing)
  addStubs(drawing)
  return { flowNodes: drawing.cards, flowEdges: drawEdges(drawing), origins: drawing.origins, drawnAs: drawing.drawnAs }
}

// ---- Energies and selection, added to what was drawn ----

/** The ΔX a line shows, or null when it shows none. */
function edgeEnergy({ ids, representative, intoTs }: TransitionData, energy: CanvasEnergy): EdgeEnergy | null {
  const view = energy.view
  if (!view) return null
  // A24, D70: a line standing for several edges shows the representatives' edge, if any.
  const id = ids.length === 1 ? ids[0] : representative
  const found = id ? view.edges[id] : undefined
  if (!id || !found) return null
  // D176: ΔX into a transition state is that step's barrier, ΔG‡.
  const barrier = intoTs.includes(id)
  const type = `Δ${energy.type}${barrier ? '‡' : ''}`
  const note =
    (barrier ? ', the barrier into a transition state' : '') +
    (ids.length > 1 ? ' (the transition between the representatives)' : '')
  if (found.delta === null)
    return { type, value: null, title: (found.message ?? 'one end has no value at this level and type') + note, barrier }
  return {
    type,
    // D175, D176: a real minus sign, as on the cards.
    value: formatDelta(found.delta, energy.settings).replace(/^-/, '−'),
    // D249: what the free species joining or leaving here say of their calculations.
    title: (energy.settings?.energy_unit ?? 'kcal/mol') + note + (found.check ? `. ⚠ ${found.check}` : ''),
    barrier,
  }
}

/** FR-EN-02: ΔX = X(target) − X(source) on each edge, or n/a (EN-3). D121: the scan path chips,
 * in the energy unit, are always shown (A68) and never feed ΔX. */
function edgesWithEnergy(edges: Edge<TransitionData>[], energy: CanvasEnergy): Edge<TransitionData>[] {
  const showEnergy = energy.showEdges && !!energy.view
  if (!showEnergy && !edges.some((edge) => edge.data?.scanPaths.length)) return edges
  const chip = (data: TransitionData) => (data.scanPaths.length ? pathChip(data.scanPaths, energy.settings) : null)
  return edges.map((edge) => ({
    ...edge,
    data: { ...edge.data!, energy: showEnergy ? edgeEnergy(edge.data!, energy) : null, paths: chip(edge.data!) },
  }))
}

/** Marks the selected boxes; every other card stays the same object. */
function withSelectedNodes(cards: FlowNode[], selection: Selection, multi: string[]): FlowNode[] {
  const chosen = new Set(multi)
  return cards.map((card) => {
    const kind = card.type === 'stub' ? null : kindOf(card)
    const selected = kind !== null && (chosen.has(card.id) || (selection?.kind === kind && selection.id === card.id))
    return selected ? { ...card, selected } : card
  })
}

/** A line standing for several transitions (A24) is selected with any of them. */
function withSelectedEdge(edges: Edge<TransitionData>[], selection: Selection): Edge<TransitionData>[] {
  if (selection?.kind !== 'edge') return edges
  return edges.map((edge) => (edge.data?.ids.includes(selection.id) ? { ...edge, selected: true } : edge))
}

// ---- Tidy ----

/** What Tidy works from, as it was when it was asked for. */
type TidyInput = {
  flow: ReturnType<typeof useReactFlow>
  data: CanvasData
  mode: ViewMode
  plainEdges: Edge<TransitionData>[]
  onTidy: (before: Positions, after: Positions, sides?: TidySides) => void
  onError: (message: string) => void
  springLayout?: (boxes: TidyBox[], links: TidyLink[], inPlace: boolean) => Promise<Positions>
}

/** The box at the top of the open canvas that holds a drawn card (itself, if it is one). */
function topBoxOf(drawnById: Map<string, FlowNode>, id: string): FlowNode | undefined {
  let node = drawnById.get(id)
  while (node?.parentId) node = drawnById.get(node.parentId)
  return node
}

/** The place of a box's step in the order of the steps, for the step columns. */
function stepOfBox(box: FlowNode, data: CanvasData): number | null {
  const stepOrder = new Map(data.steps.map((step, index) => [step.id, index]))
  const place = (stepId: string | null | undefined) => (stepId ? (stepOrder.get(stepId) ?? null) : null)
  if (box.type === 'cgroup') return place((box.data as GroupData).group.step_id)
  if (box.type === 'csub') {
    // A box takes the earliest step of what is inside it, at any depth.
    const subs = subsOf(data)
    const inside = [...data.nodes, ...data.groups]
      .filter((record) => record.canvas_id && isWithin(subs, record.canvas_id, box.id))
      .map((record) => place(record.step_id))
      .filter((found): found is number => found !== null)
    return inside.length ? Math.min(...inside) : null
  }
  const { node, standsFor } = box.data as StructureData
  return place(standsFor ? data.groups.find((group) => group.id === standsFor)?.step_id : node.step_id)
}

/**
 * D199: the boxes Tidy lays out: the cards drawn at the top of the open canvas at their measured
 * size. A group or an expanded sub-investigation moves whole, so its inside keeps its own layout;
 * rim stubs are not records of this canvas and stay out. With two or more selected (and not `all`)
 * only those move; the others stay put and are kept clear of.
 */
function tidyBoxes({ flow, data, mode }: TidyInput, drawn: FlowNode[], all: boolean): TidyBox[] {
  const drawnById = new Map(drawn.map((node) => [node.id, node]))
  const top = drawn.filter((node) => !node.parentId && !node.hidden && node.type !== 'stub')
  const chosen = new Set(drawn.filter((node) => node.selected).map((node) => topBoxOf(drawnById, node.id)?.id))
  const some = !all && top.filter((node) => chosen.has(node.id)).length >= 2
  return top.map((node) => {
    const measured = flow.getInternalNode(node.id)?.measured
    const styled = (value: unknown) => (typeof value === 'number' ? value : undefined)
    return {
      id: node.id,
      x: node.position.x,
      y: node.position.y,
      w: measured?.width ?? styled(node.style?.width) ?? NODE_WIDTH,
      h: measured?.height ?? styled(node.style?.height) ?? CARD_HEIGHT[mode],
      step: stepOfBox(node, data),
      moves: !some || chosen.has(node.id),
    }
  })
}

/** The arrows as links between the boxes Tidy lays out. */
function tidyLinks(edges: Edge<TransitionData>[], drawnById: Map<string, FlowNode>): TidyLink[] {
  return edges.flatMap((edge) => {
    const source = topBoxOf(drawnById, edge.source)?.id
    const target = topBoxOf(drawnById, edge.target)?.id
    if (!source || !target) return []
    const link: TidyLink = { source, target }
    if (isSide(edge.sourceHandle)) link.sourceSide = edge.sourceHandle
    if (isSide(edge.targetHandle)) link.targetSide = edge.targetHandle
    return [link]
  })
}

/** The boxes Tidy moved, where they were and where they go, under the record each stands for: a
 * node drawn in place of its group moves the group (A23). */
function tidiedMoves(boxes: TidyBox[], placed: Positions, drawnById: Map<string, FlowNode>) {
  const record = (id: string) => (drawnById.get(id)?.data as { standsFor?: string } | undefined)?.standsFor ?? id
  const before: Positions = {}
  const after: Positions = {}
  for (const box of boxes) {
    const to = placed[box.id]
    if (!to || (Math.abs(to.x - box.x) < 0.5 && Math.abs(to.y - box.y) < 0.5)) continue
    before[record(box.id)] = { x: box.x, y: box.y }
    after[record(box.id)] = to
  }
  return { before, after }
}

/** D207: with springs the boxes sit at every angle, so each arrow between two tidied boxes is
 * turned to leave and arrive on the sides that face each other. */
function turnedSides(
  { data, plainEdges }: TidyInput,
  boxes: TidyBox[],
  placed: Positions,
  drawnById: Map<string, FlowNode>,
): TidySides {
  const sides: TidySides = { before: {}, after: {} }
  const moved = new Set(boxes.filter((box) => box.moves).map((box) => box.id))
  const rect = new Map(boxes.map((box) => [box.id, { ...box, ...(placed[box.id] ?? {}) }]))
  const transitions = new Map(data.transitions.map((transition) => [transition.id, transition]))
  for (const edge of plainEdges) {
    const source = topBoxOf(drawnById, edge.source)?.id
    const target = topBoxOf(drawnById, edge.target)?.id
    if (!source || !target || source === target || !moved.has(source) || !moved.has(target)) continue
    const facing = facingSides(rect.get(source)!, rect.get(target)!)
    for (const id of edge.data?.ids ?? [edge.id]) {
      const transition = transitions.get(id)
      if (!transition) continue
      if (transition.source_side === facing.source_side && transition.target_side === facing.target_side) continue
      sides.before[id] = { source_side: transition.source_side, target_side: transition.target_side }
      sides.after[id] = facing
    }
  }
  return sides
}

/** D199: Tidy the selection (two or more boxes on the open canvas), else everything on it, in
 * step columns or (D207) with the springs layout, and hand the moves to the app to save. */
async function tidyCanvas(input: TidyInput, all: boolean, layout: TidyMode) {
  const { flow, plainEdges, springLayout, onTidy, onError } = input
  const drawn = flow.getNodes()
  const drawnById = new Map(drawn.map((node) => [node.id, node]))
  const boxes = tidyBoxes(input, drawn, all)
  const links = tidyLinks(plainEdges, drawnById)
  let placed: Positions
  try {
    if (layout === 'columns') placed = tidy(boxes, links)
    else if (springLayout) placed = await springLayout(boxes, links, layout === 'settle')
    else return
  } catch (err) {
    onError(`Could not tidy the canvas: ${String(err)}`)
    return
  }
  const { before, after } = tidiedMoves(boxes, placed, drawnById)
  const sides = layout !== 'columns' ? turnedSides(input, boxes, placed, drawnById) : undefined
  onTidy(before, after, sides)
}

// ---- The image export ----

type ImageArea = 'viewport' | 'full'
type ImageFormat = 'png' | 'svg'

/** The canvas drawn as an image (a data URL): what the window shows, or all of it. */
async function canvasImageUrl(
  flow: ReturnType<typeof useReactFlow>,
  wrapper: HTMLDivElement | null,
  what: ImageArea,
  format: ImageFormat,
): Promise<string> {
  const viewport = wrapper?.querySelector<HTMLElement>('.react-flow__viewport')
  if (!viewport || !wrapper) throw new Error('the canvas is not drawn')
  let width = wrapper.clientWidth
  let height = wrapper.clientHeight
  let transform = flow.getViewport()
  if (what === 'full') {
    const bounds = getNodesBounds(flow.getNodes())
    width = Math.min(8000, Math.max(400, Math.ceil(bounds.width * 1.1)))
    height = Math.min(8000, Math.max(300, Math.ceil(bounds.height * 1.1)))
    transform = getViewportForBounds(bounds, width, height, 0.1, 2, '2.4%')
  }
  const options = {
    backgroundColor: colourToken('--bg'), // D185: as the canvas is shown
    width,
    height,
    pixelRatio: format === 'png' ? 2 : 1,
    // D344: the marks of a pathway being built are not part of the picture.
    filter: (element: HTMLElement) => !element.classList?.contains('build-mark'),
    style: {
      width: `${width}px`,
      height: `${height}px`,
      transform: `translate(${transform.x}px, ${transform.y}px) scale(${transform.zoom})`,
    },
  }
  return format === 'png' ? toPng(viewport, options) : toSvg(viewport, options)
}

// ---- Keys ----

/** What the keys pressed on a focused card or arrow act on. */
type ElementKeys = {
  flow: ReturnType<typeof useReactFlow>
  selection: Selection
  multi: string[]
  /** Puts the cards back as the app has them selected. */
  resetNodes: () => void
  onNodeClick: (event: MouseEvent, node: FlowNode) => void
  onEdgeClick: (event: MouseEvent, edge: Edge) => void
  onPaneClick: () => void
}

function escapeOnElement(event: ReactKeyboardEvent, { selection, multi, resetNodes, onPaneClick }: ElementKeys) {
  if (dialogOpen() || document.querySelector('[role="menu"]')) return
  if (selection || multi.length) {
    // As a click on the empty canvas; Esc does no more than that (it may also go up, D193).
    event.stopPropagation()
    event.preventDefault()
    onPaneClick()
  } else resetNodes() // React Flow may have selected the card it was pressed on
}

/** D330: React Flow takes Enter, Space and Escape on a focused card or arrow for its own
 * selection only; the app's follows as a click would. */
function onElementKey(event: ReactKeyboardEvent, keys: ElementKeys) {
  const element = event.target as HTMLElement
  const isNode = element.classList.contains('react-flow__node')
  if (!isNode && !element.classList.contains('react-flow__edge')) return
  if (event.key === 'Escape') {
    escapeOnElement(event, keys)
    return
  }
  if (event.key !== 'Enter' && event.key !== ' ') return
  const { flow, multi, onNodeClick, onEdgeClick } = keys
  const id = element.getAttribute('data-id')
  const node = isNode ? flow.getNode(id ?? '') : undefined
  const edge = isNode ? undefined : flow.getEdge(id ?? '')
  const adding = event.ctrlKey || event.metaKey || event.shiftKey
  // Space on the one selected card is left to the app: it opens the 3D view (D184).
  if (event.key === ' ' && !adding && !multi.length && node?.selected) return
  // Not also the app's Space, which would act on what this has only just selected.
  event.stopPropagation()
  event.preventDefault()
  if (node) onNodeClick(event as unknown as MouseEvent, node)
  else if (edge) onEdgeClick(event as unknown as MouseEvent, edge)
}

// ---- Hooks ----

type CanvasViewProps = {
  data: CanvasData
  mode: ViewMode
  energy: CanvasEnergy
  filters: Filters
  selection: Selection
  multi: string[]
  focus: { id: string; n: number } | null
  /** The centring asked for by `focus` was done. */
  onFocused?: () => void
  expanded: Set<string>
  onToggleGroup: (id: string) => void
  onGroupLayout: (id: string, layout: GroupLayout) => void
  onGroupOrder?: (id: string) => void
  onSelect: (selection: Selection) => void
  onMultiSelect: (nodeIds: string[]) => void
  onToggleNode: (id: string) => void
  onConnect: (source: string, target: string, sides: TransitionSides) => void
  onMoveEnds: (transitionIds: string[], sides: TransitionSides) => void
  onAddNode: (position: { x: number; y: number }) => void
  onDropFiles: (files: File[], targetId: string | null, position: { x: number; y: number }) => void
  onPositions: (positions: Record<string, { x: number; y: number }>) => void
  onError: (message: string) => void
  /** D85: edit a note (double-click), and (D87) save how it is drawn: collapsed, its size,
   * where it floats. */
  onOpenNote?: (noteId: string) => void
  onLayoutNote?: (noteId: string, layout: Partial<NoteLayout>) => void
  /** D121: a click on an edge's scan path chip; by default it selects the edge. */
  onOpenPaths?: (transitionId: string) => void
  /** D182: the empty canvas's "Import output files…", the outline's Import. */
  onImport?: () => void
  /** The shared read-only copy (D79): nothing can be moved, connected, added or dropped. */
  readOnly?: boolean
  /** D180: where Fit and Export go (the app's canvas toolbar); null until it is there. Without
   * it they float in the canvas's top-right corner (the read-only copy). */
  tools?: HTMLElement | null
  /** D184: right-click menus; without it (the read-only copy) the browser's own menu shows. */
  onContextMenu?: CanvasContextMenu
  /** D184: "fit" (the selection, else everything) or "fit-all", from a menu, the palette or F. */
  asked?: Request | null
  /** D193: the sub-investigation whose canvas is open; null for the main canvas. */
  canvasId?: string | null
  /** D193: open a box's canvas (its Open button, a double-click). */
  onOpenSub?: (id: string) => void
  /** D193: a rim stub's record, outside the open canvas: go out to it. */
  onOpenRecord?: (id: string) => void
  /** D199: Tidy moved these records (their places before and after); none in the read-only copy. */
  onTidy?: (before: Positions, after: Positions, sides?: TidySides) => void
  /** D199: puts the last Tidy's cards back; only while there is one to undo. */
  onUndoTidy?: () => void
  /** D210: whether the groups button expands them all (some is collapsed) or collapses them;
   * no button when the open canvas shows no group. */
  groupsToOpen?: boolean
  onGroupsOpen?: (open: boolean) => void
  /** D226: an image of the canvas that was asked for (`image:…`), as a data URL. */
  onImage?: (name: string, url: string) => void
  /** D207: the springs layout (ELK), handed in by the app so the read-only copy, which has no
   * Tidy, does not carry it. */
  springLayout?: (boxes: TidyBox[], links: TidyLink[], inPlace: boolean) => Promise<Positions>
  /** D344: the pathway being built in the drawer, and the node pointed at there; none in the
   * read-only copy. */
  build?: CanvasBuild | null
  /** D344: "+ Next" or "+ Before" on a card. */
  onBuildStep?: (side: BuildSide, id: string) => void
}

/** Cards that move, appear or are measured can free or block a label's spot, so the label
 * placer is told of them. React Flow keeps the cards in a store of their own, apart from the
 * view's transform, the canvas size and an arrow being drawn, so a pan, zoom or resize does not
 * measure every card on each frame. */
function useLabelsFollowCards() {
  const { nodesStore } = useReactFlowStoreApi()
  const placer = useLabelPlacer()
  useEffect(() => {
    const unsubscribe = nodesStore.subscribe(() => placer.cardsChanged())
    return () => {
      unsubscribe()
      placer.dispose()
    }
  }, [nodesStore, placer])
}

/** The app's handlers for the cards and the edges' chips. They are handed to the cards' data and
 * to contexts, so they keep one identity and a new function from the app redraws no card. */
function useCardHandlers(props: CanvasViewProps) {
  const { onOpenPaths, onSelect } = props
  return {
    pathChipClick: useStable((id: string) => (onOpenPaths ? onOpenPaths(id) : onSelect({ kind: 'edge', id }))),
    toggleGroup: useStable(props.onToggleGroup),
    groupLayout: useStable(props.onGroupLayout),
    groupOrder: useStableOptional(props.onGroupOrder),
    openSub: useStableOptional(props.onOpenSub),
    openNote: useStableOptional(props.onOpenNote),
    layoutNote: useStableOptional(props.onLayoutNote),
  }
}

type ElementsInput = Pick<CanvasViewProps, 'data' | 'mode' | 'energy' | 'filters' | 'selection' | 'multi' | 'expanded'> & {
  canvasId: string | null
  readOnly: boolean
  handlers: ReturnType<typeof useCardHandlers>
}

/** What React Flow is to draw: the cards and arrows, with their energies and the selection. */
function useDrawnElements(input: ElementsInput) {
  const { data, mode, energy, filters, selection, multi, expanded, canvasId, readOnly } = input
  const { toggleGroup, groupLayout, groupOrder, openSub, openNote, layoutNote } = input.handlers
  const colours = useMemo(() => new Map(data.branches.map((branch) => [branch.id, branch.colour])), [data.branches])
  // D85: one list per node, kept while the notes do not change, so a collapsed note stays so.
  const notesByNode = useMemo(() => {
    const found = new Map<string, Note[]>()
    for (const note of data.notes ?? []) found.set(note.node_id, [...(found.get(note.node_id) ?? []), note])
    return found
  }, [data.notes])
  const noteActions: NoteActions = useMemo(
    () => ({ onOpen: readOnly ? undefined : openNote, onLayout: readOnly ? undefined : layoutNote }),
    [readOnly, openNote, layoutNote],
  )
  const stepNames = useMemo(
    () => new Map(data.steps.map((step) => [step.id, step.name || 'Unnamed step'])),
    [data.steps],
  )

  // Nodes show energies only in energy mode, and in structure mode once a reference is chosen
  // (D73, ΔX below the structure), so only then do energy changes rebuild them. Rebuilding
  // every node when the energy view arrives, just after the canvas loaded, left React Flow
  // re-measuring nodes and occasionally dropping edges or a click.
  const nodeEnergySource =
    mode === 'energy' || (mode === 'structure' && energy.referenceId) ? energy : null

  // D197: only a group that shows its members' populations rebuilds the cards on a new view.
  const populations = data.groups.some((group) => group.show_populations) ? energy.view?.populations : undefined

  // The cards and arrows without the selection, which a second pass below adds.
  const { flowNodes: plainNodes, flowEdges: plainEdges, origins, drawnAs } = useMemo(
    () =>
      drawCanvas({
        data, mode, nodeEnergySource, populations, filters, expanded, colours, stepNames,
        toggleGroup, groupLayout, groupOrder, notesByNode, noteActions, canvasId, openSub,
      }),
    [data, mode, nodeEnergySource, populations, filters, expanded, colours, stepNames, toggleGroup, groupLayout, groupOrder, notesByNode, noteActions, canvasId, openSub],
  )

  const energyEdges = useMemo(() => edgesWithEnergy(plainEdges, energy), [plainEdges, energy])

  // The selection: a click makes new objects only of the boxes and the arrow it selects; every
  // other one, and every card's data, is kept as it was, so their memoised components and React
  // Flow's own copies are not drawn again. A multi-selection holds nodes, groups and boxes.
  const flowNodes = useMemo(() => withSelectedNodes(plainNodes, selection, multi), [plainNodes, selection, multi])
  const flowEdges = useMemo(() => withSelectedEdge(energyEdges, selection), [energyEdges, selection])
  return { flowNodes, flowEdges, plainEdges, origins, drawnAs }
}

/** A local copy of the cards, so dragging is smooth; replaced whenever the records change. */
function useDraggedNodes(flowNodes: FlowNode[], flow: ReturnType<typeof useReactFlow>) {
  const updateNodeInternals = useUpdateNodeInternals()
  const [nodes, setNodes] = useState<FlowNode[]>(flowNodes)
  const [shown, setShown] = useState(flowNodes)
  if (shown !== flowNodes) {
    setShown(flowNodes)
    // Keep each node's measured size: React Flow hides a node until it has one, and a node
    // whose size did not change is never measured again.
    setNodes((current) => {
      const before = new Map(current.map((node) => [node.id, node]))
      return flowNodes.map((node) => {
        const old = before.get(node.id)
        if (!old?.measured) return node
        // A card that changed in nothing else (another was clicked) stays the same object, so
        // React Flow does not draw it again.
        return sameButMeasured(old, node) ? old : { ...node, measured: old.measured }
      })
    })
  }
  // React Flow draws an edge only once both of its nodes have measured handles. A node that
  // was replaced before its first measurement arrived can be left without them, and since its
  // size does not change it is never measured again, so its edges stay hidden. Measure any
  // such node once more after each change.
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const stale = nodes
        .map((node) => flow.getInternalNode(node.id))
        .filter((node) => node && !node.hidden && !node.internals.handleBounds)
        .map((node) => node!.id)
      if (stale.length) updateNodeInternals(stale)
    })
    return () => cancelAnimationFrame(frame)
  }, [nodes, flow, updateNodeInternals])

  const onNodesChange = useCallback(
    (changes: NodeChangeset) => setNodes((current) => changes.applyTo(current)),
    [],
  )
  return { nodes, setNodes, onNodesChange }
}

/** The canvas is aria-busy while a fit or centring it started itself is waiting or running, so
 * nothing is aimed at a card that is about to move (the UI tests' canvasSettled waits for it).
 * Set on the element, not through state, so the canvas is not drawn again for it. */
function useBusyMoves(wrapper: RefObject<HTMLDivElement | null>) {
  const moves = useRef(0)
  const moving = useCallback((by: number) => {
    moves.current += by
    if (moves.current) wrapper.current?.setAttribute('aria-busy', 'true')
    else wrapper.current?.removeAttribute('aria-busy')
  }, [wrapper])
  const move = useCallback(
    (go: () => Promise<unknown>) => {
      moving(1)
      void go().finally(() => moving(-1))
    },
    [moving],
  )
  return { moving, move }
}

type CentreInput = Pick<CanvasViewProps, 'focus' | 'onFocused'> & {
  nodes: FlowNode[]
  flow: ReturnType<typeof useReactFlow>
  move: ReturnType<typeof useBusyMoves>['move']
}

/** Centres the card the app asks for. A card just made (an import, Add node) is not in the flow
 * yet when its centring is asked for, so the request waits for the cards to change. */
function useCentreOnFocus({ focus, onFocused, nodes, flow, move }: CentreInput) {
  const focused = useRef<typeof focus>(null)
  useLayoutEffect(() => {
    if (!focus || focused.current === focus) return
    const internal = flow.getInternalNode(focus.id)
    if (!internal) return
    focused.current = focus
    onFocused?.()
    const { x, y } = internal.internals.positionAbsolute
    const width = internal.measured.width ?? NODE_WIDTH
    const height = internal.measured.height ?? 60
    move(() => flow.setCenter(x + width / 2, y + height / 2, { zoom: Math.max(flow.getZoom(), 1), duration: 300 }))
  }, [focus, onFocused, nodes, flow, move])
}

/** D193: a canvas switched to (Open, the breadcrumb, Esc) is fitted into view once drawn.
 * Busy from the switch itself (a layout effect, so in the same frame as the new canvas). */
function useFitOnCanvasSwitch(
  canvasId: string | null,
  flow: ReturnType<typeof useReactFlow>,
  moving: ReturnType<typeof useBusyMoves>['moving'],
) {
  const shownCanvas = useRef(canvasId)
  useLayoutEffect(() => {
    if (shownCanvas.current === canvasId) return
    shownCanvas.current = canvasId
    moving(1)
    let waiting = true
    const timer = setTimeout(() => {
      waiting = false
      void flow.fitView({ ...FIT_VIEW, duration: 200 }).finally(() => moving(-1))
    }, 80)
    return () => {
      clearTimeout(timer)
      if (waiting) moving(-1)
    }
  }, [canvasId, flow, moving])
}

/** What the toolbar and the app's requests can ask of the canvas. */
type CanvasActions = {
  flow: ReturnType<typeof useReactFlow>
  tidyUp: (all: boolean, layout?: TidyMode) => Promise<void>
  fitAll: () => Promise<boolean>
  fitSelection: () => Promise<boolean>
  exportImage: (what: ImageArea, format: ImageFormat, hand?: (name: string, url: string) => void) => Promise<void>
  onImage?: (name: string, url: string) => void
}

/** Does what a request to the canvas says. */
function runCanvasAction(action: string, { flow, tidyUp, fitAll, fitSelection, exportImage, onImage }: CanvasActions) {
  // "tidy" (the selection, else everything) or "tidy-all", with ":mode" (step columns without).
  const [what, layout] = action.split(':') as [string, TidyMode | undefined]
  if (what === 'tidy' || what === 'tidy-all') void tidyUp(what === 'tidy-all', layout ?? 'columns')
  // D226: "image:full:png", handed to the app rather than downloaded.
  // "export:…" is the same image saved as a download, as the Export menu does (D330).
  else if (what === 'image' || what === 'export') {
    const [, part, format] = action.split(':')
    const hand = what === 'image' ? onImage : undefined
    void exportImage(part === 'viewport' ? 'viewport' : 'full', format === 'svg' ? 'svg' : 'png', hand)
  }
  else if (action.startsWith('fit:'))
    void flow.fitView({ nodes: action.slice(4).split(',').map((id) => ({ id })), duration: 300, maxZoom: 1.5 })
  else if (action === 'fit-all' || (action === 'fit' && !flow.getNodes().some((node) => node.selected))) void fitAll()
  else if (action === 'fit') void fitSelection()
}

/** Files dragged onto the canvas: whether some are over it, and what dropping them does. */
function useFileDrop(props: CanvasViewProps, flow: ReturnType<typeof useReactFlow>, readOnly: boolean) {
  const [dragging, setDragging] = useState(false)
  const dropTarget = (event: DragEvent) => {
    const element = (event.target as HTMLElement).closest('.react-flow__node')
    const id = element?.getAttribute('data-id') ?? null
    return id && props.data.nodes.some((node) => node.id === id) ? id : null
  }
  const onDragOver = (event: DragEvent) => {
    if (readOnly || !event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    setDragging(true)
  }
  const onDragLeave = () => setDragging(false)
  const onDrop = (event: DragEvent) => {
    event.preventDefault()
    setDragging(false)
    if (readOnly) return
    const files = Array.from(event.dataTransfer.files)
    if (files.length) props.onDropFiles(files, dropTarget(event), flowPosition(flow, event))
  }
  return { dragging, onDragOver, onDragLeave, onDrop }
}

/** Where on the canvas a point of the window is. */
function flowPosition(flow: ReturnType<typeof useReactFlow>, event: { clientX: number; clientY: number }) {
  return flow.screenToFlowPosition({ x: event.clientX, y: event.clientY })
}

/** React Flow's click handlers, and the proposal badge's: what a click selects or opens. They
 * are stable, so React Flow copies no new one into its store. */
function useClickHandlers({ onSelect, onToggleNode, onOpenSub, onOpenRecord }: CanvasViewProps) {
  const onNodeClick = useStable((event: MouseEvent, node: FlowNode) => {
    // D193: a stub at the rim stands for a record outside the open sub-investigation.
    if (node.type === 'stub') {
      onOpenRecord?.(node.id.slice('stub:'.length))
      return
    }
    // A click with Ctrl, Cmd or Shift adds to the selection instead of replacing it; a
    // group can be part of it too, to add nodes to the group (A20).
    if (event.ctrlKey || event.metaKey || event.shiftKey) {
      onToggleNode(node.id)
      return
    }
    onSelect({ kind: kindOf(node), id: node.id })
  })
  const onNodeDoubleClick = useStable((_: MouseEvent, node: FlowNode) => {
    // A128: a double-click opens a box's canvas.
    if (node.type === 'csub') onOpenSub?.(node.id)
  })
  const onEdgeClick = useStable((_: MouseEvent, edge: Edge) => onSelect({ kind: 'edge', id: edge.id }))
  const proposalClick = useStable((id: string) => onSelect({ kind: 'edge', id }))
  const onPaneClick = useStable(() => onSelect(null))
  return { flowProps: { onNodeClick, onNodeDoubleClick, onEdgeClick, onPaneClick }, proposalClick }
}

/** React Flow's right-click handlers, which ask the app for a menu. */
function useContextMenuHandlers(onContextMenu: CanvasContextMenu | undefined, flow: ReturnType<typeof useReactFlow>) {
  const menuAt = (event: { clientX: number; clientY: number; preventDefault: () => void }, target: CanvasTarget) => {
    if (!onContextMenu) return
    event.preventDefault()
    onContextMenu(target, { x: event.clientX, y: event.clientY })
  }
  return {
    onNodeContextMenu: useStable((event: MouseEvent, node: FlowNode) => {
      if (node.type === 'stub') return event.preventDefault()
      menuAt(event, { kind: kindOf(node), id: node.id })
    }),
    onEdgeContextMenu: useStable((event: MouseEvent, edge: Edge) => menuAt(event, { kind: 'edge', id: edge.id })),
    onSelectionContextMenu: useStable((event: MouseEvent) => menuAt(event, { kind: 'selection' })),
    onPaneContextMenu: useStable((event: MouseEvent | globalThis.MouseEvent) =>
      menuAt(event, { kind: 'pane', at: flowPosition(flow, event) }),
    ),
  }
}

/** React Flow's handlers for a box selection (Shift-drag); single clicks are handled by the
 * click handlers, so the app owns the selection. */
function useBoxSelection(flow: ReturnType<typeof useReactFlow>, onMultiSelect: CanvasViewProps['onMultiSelect']) {
  return useStable(() => {
    const ids = flow
      .getNodes()
      .filter((node) => node.selected)
      .map((node) => node.id)
    if (ids.length) onMultiSelect(ids)
  })
}

/** React Flow's handlers for drawing a new arrow and for moving an arrow's end. */
function useArrowHandlers({ onConnect, onMoveEnds, onError }: CanvasViewProps) {
  const connect = useStable((connection: Connection) => {
    if (connection.source && connection.target) onConnect(connection.source, connection.target, sides(connection))
  })
  const reconnect = useStable((old: Edge, connection: Connection) => {
    // A29: dragging an arrow's end moves it to another side of the same box. Moving it to
    // another box would make it a different transition, so that is refused.
    if (connection.source !== old.source || connection.target !== old.target) {
      onError("An arrow's end can only move to another side of the same box. To join other boxes, draw a new transition.")
      return
    }
    const ids = (old.data as TransitionData | undefined)?.ids ?? [old.id]
    onMoveEnds(ids, sides(connection))
  })
  return { onConnect: connect, onReconnect: reconnect }
}

/** Saves where cards were dragged to. `origins` are the expanded boxes' own layouts. */
function useSaveDragged(origins: Map<string, Point>, onPositions: CanvasViewProps['onPositions']) {
  return useStable((_: unknown, __: FlowNode, dragged: FlowNode[]) => {
    const moved: Record<string, { x: number; y: number }> = {}
    for (const card of dragged) {
      // D193: a card inside an expanded box moves in the box's own layout.
      const origin = card.parentId ? origins.get(card.parentId) : { x: 0, y: 0 }
      if (!origin) continue // a group's member, placed by its group
      // A node drawn in place of its group moves the group (A23).
      const id = (card.data as { standsFor?: string }).standsFor ?? card.id
      moved[id] = { x: card.position.x + origin.x, y: card.position.y + origin.y }
    }
    if (Object.keys(moved).length) onPositions(moved)
  })
}

// ---- Toolbar and overlays ----

type ToolsProps = Pick<CanvasViewProps, 'onUndoTidy' | 'groupsToOpen' | 'onGroupsOpen'> & {
  /** Whether the buttons float over the canvas, rather than sit in the app's toolbar. */
  floating: boolean
  onFit: () => void
  /** Tidy the selection, else everything; none where the canvas cannot be tidied. */
  onTidyUp?: (layout: TidyMode) => void
  onExport: CanvasActions['exportImage']
}

/** UI5 (D174): Fit, Tidy, Undo tidy, Expand groups and Export: icon and short label, the full
 * name in the tooltip. D180: in the app they sit in the canvas toolbar above, drawn there through
 * a portal so they keep this canvas's view. */
function CanvasTools({ floating, onFit, onTidyUp, onUndoTidy, groupsToOpen, onGroupsOpen, onExport }: ToolsProps) {
  const toolClass = floating ? undefined : 'quiet'
  return (
    <>
      <button
        className={toolClass}
        title="Fit to selection"
        aria-label="Fit to selection"
        onClick={onFit}
      >
        <Icon name="fit" />
        <span className="tb-label">Fit</span>
      </button>
      {onTidyUp && (
        <Menu
          label="Tidy"
          buttonClass={toolClass}
          buttonLabel="Tidy ▾"
          title="Tidy: lay out the selection, or the whole canvas, with no overlaps"
          items={TIDY_MODES.map(({ mode: layout, label, title }) => ({ label, title, onSelect: () => onTidyUp(layout) }))}
        >
          <Icon name="tidy" />
          <span className="tb-label">Tidy</span>
          <Icon name="chevron" />
        </Menu>
      )}
      {onUndoTidy && (
        <button className={toolClass} title="Undo tidy: put the cards back where they were" aria-label="Undo tidy" onClick={onUndoTidy}>
          <Icon name="undo" />
          <span className="tb-label">Undo tidy</span>
        </button>
      )}
      {groupsToOpen !== undefined && onGroupsOpen && (
        <button
          className={toolClass}
          title={groupsToOpen ? 'Expand every group on this canvas' : 'Collapse every group on this canvas'}
          aria-label={groupsToOpen ? 'Expand all groups' : 'Collapse all groups'}
          onClick={() => onGroupsOpen(groupsToOpen)}
        >
          <Icon name="group" />
          <span className="tb-label">{groupsToOpen ? 'Expand groups' : 'Collapse groups'}</span>
        </button>
      )}
      <Menu
        label="Export image"
        buttonClass={toolClass}
        buttonLabel="Export image ▾"
        title="Export image"
        items={[
          { label: 'Visible area as PNG', onSelect: () => onExport('viewport', 'png') },
          { label: 'Whole canvas as PNG', onSelect: () => onExport('full', 'png') },
          { label: 'Visible area as SVG', onSelect: () => onExport('viewport', 'svg') },
          { label: 'Whole canvas as SVG', onSelect: () => onExport('full', 'svg') },
        ]}
      >
        <Icon name="download" />
        <span className="tb-label">Export</span>
        <Icon name="chevron" />
      </Menu>
    </>
  )
}

/** D193: whether nothing is drawn on the open canvas itself (its rim stubs aside). */
function isEmptyCanvas(data: CanvasData, canvasId: string | null): boolean {
  return (
    !data.nodes.some((node) => (node.canvas_id ?? null) === canvasId && !node.on_edge) &&
    !data.groups.some((group) => (group.canvas_id ?? null) === canvasId) &&
    !subsOf(data).some((sub) => sub.parent_id === canvasId)
  )
}

/** What an open sub-investigation with nothing in it says. */
function EmptySubCanvas({ readOnly }: { readOnly: boolean }) {
  return (
    <div className="canvas-empty">
      <EmptyState icon="layers" title="This sub-investigation is empty">
        Move nodes, groups or other sub-investigations into it with Move to… on their menus
        {readOnly ? '.' : ', or double-click here to add a node.'}
      </EmptyState>
    </div>
  )
}

type EmptyMainProps = Pick<CanvasViewProps, 'onImport'> & { readOnly: boolean; onAddFirst: () => void }

/** What an investigation with nothing on its main canvas says, with ways to start. */
function EmptyMainCanvas({ readOnly, onAddFirst, onImport }: EmptyMainProps) {
  return (
    <div className="canvas-empty">
      {readOnly ? (
        <EmptyState icon="hexagon" title="This investigation has no nodes">
          Nothing was drawn on its canvas when this copy was made.
        </EmptyState>
      ) : (
        <EmptyState
          icon="hexagon"
          title="An empty canvas"
          actions={
            <>
              <button className="primary" onClick={onAddFirst}>
                <Icon name="plus" />
                Add the first node
              </button>
              {onImport && (
                <button onClick={onImport}>
                  <Icon name="upload" />
                  Import output files…
                </button>
              )}
            </>
          }
        >
          Each node is one structure on the mechanism: add one by hand, or import Gaussian, ORCA, xTB or CREST
          outputs with their energies. You can also double-click the canvas to add a node there, or drop output
          files onto it.
        </EmptyState>
      )}
    </div>
  )
}

// ---- The canvas ----

/** The mechanism as a React Flow canvas: a card for each node, group and sub-investigation and
 * an arrow for each transition, with the toolbar and the empty-canvas messages. */
function CanvasView(props: CanvasViewProps) {
  const { data, mode, selection, multi, onAddNode, onError, readOnly = false, tools, canvasId = null, onTidy } = props
  const flow = useReactFlow()
  const theme = useTheme() // D185: React Flow's own colours follow the theme
  useLabelsFollowCards()
  const handlers = useCardHandlers(props)
  const wrapper = useRef<HTMLDivElement>(null)
  const drop = useFileDrop(props, flow, readOnly)
  // D175: handles show only on a hovered or selected card, and on every card while an arrow is drawn.
  const connecting = useConnection((connection) => connection.inProgress)
  const { flowNodes, flowEdges, plainEdges, origins, drawnAs } = useDrawnElements({ ...props, canvasId, readOnly, handlers })
  const buildMarks = useBuildMarks(props.build, drawnAs, props.onBuildStep)
  const { nodes, setNodes, onNodesChange } = useDraggedNodes(flowNodes, flow)
  const { moving, move } = useBusyMoves(wrapper)
  useCentreOnFocus({ focus: props.focus, onFocused: props.onFocused, nodes, flow, move })

  // The Controls' fit (everything), and the toolbar's Fit (the selection).
  const fitAll = () => flow.fitView({ ...FIT_VIEW, duration: 300 })
  const fitSelection = () =>
    flow.fitView({ nodes: flow.getNodes().filter((node) => node.selected), duration: 300, maxZoom: 1.5 })
  const tidyUp = async (all: boolean, layout: TidyMode = 'columns') => {
    if (!onTidy) return
    const { springLayout } = props
    await tidyCanvas({ flow, data, mode, plainEdges, onTidy, onError, springLayout }, all, layout)
  }
  // The Export menu saves it as a download; D226: one Claude asked for goes to the app instead.
  const exportImage: CanvasActions['exportImage'] = (what, format, hand) =>
    canvasImageUrl(flow, wrapper.current, what, format).then(
      (url) => (hand ?? ((name, made) => download(made, name)))(`canvas-${what}.${format}`, url),
      (err: unknown) => onError(`Could not export the image: ${String(err)}`),
    )
  useRequest(props.asked, 'canvas', (action) =>
    runCanvasAction(action, { flow, tidyUp, fitAll, fitSelection, exportImage, onImage: props.onImage }),
  )
  useFitOnCanvasSwitch(canvasId, flow, moving)

  const clicks = useClickHandlers(props)
  const menus = useContextMenuHandlers(props.onContextMenu, flow)
  const onSelectionEnd = useBoxSelection(flow, props.onMultiSelect)
  const arrows = useArrowHandlers(props)
  const onNodeDragStop = useSaveDragged(origins, props.onPositions)

  const addFirstNode = () => {
    const box = wrapper.current?.getBoundingClientRect()
    const middle = box ? { clientX: box.left + box.width / 2, clientY: box.top + box.height / 2 } : null
    onAddNode(middle ? flowPosition(flow, middle) : { x: 0, y: 0 })
  }
  const canvasTools = (
    <CanvasTools
      floating={tools === undefined}
      onFit={() => void fitSelection()}
      onTidyUp={onTidy && !readOnly ? (layout) => void tidyUp(false, layout) : undefined}
      onUndoTidy={readOnly ? undefined : props.onUndoTidy}
      groupsToOpen={props.groupsToOpen}
      onGroupsOpen={props.onGroupsOpen}
      onExport={exportImage}
    />
  )
  const emptyHere = isEmptyCanvas(data, canvasId)

  return (
    <div
      ref={wrapper}
      className={`canvas${drop.dragging ? ' dragging' : ''}${connecting ? ' connecting' : ''}${readOnly ? ' read-only' : ''}`}
      aria-label="Canvas"
      onKeyDown={(event) =>
        onElementKey(event, {
          flow, selection, multi, resetNodes: () => setNodes(flowNodes), ...clicks.flowProps,
        })
      }
      onDoubleClick={(event: MouseEvent) => {
        if (readOnly) return
        if ((event.target as HTMLElement).classList.contains('react-flow__pane')) onAddNode(flowPosition(flow, event))
      }}
      onDragOver={drop.onDragOver}
      onDragLeave={drop.onDragLeave}
      onDrop={drop.onDrop}
    >
      <PathChipClick.Provider value={handlers.pathChipClick}>
      <ProposalClick.Provider value={clicks.proposalClick}>
      <BuildContext.Provider value={buildMarks}>
      <ReactFlow
        nodes={nodes}
        edges={flowEdges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        {...clicks.flowProps}
        {...menus}
        {...arrows}
        onSelectionEnd={onSelectionEnd}
        onNodeDragStop={onNodeDragStop}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        edgesReconnectable={!readOnly}
        connectionMode={ConnectionMode.Loose}
        isValidConnection={isValidConnection}
        deleteKeyCode={null}
        zoomOnDoubleClick={false}
        multiSelectionKeyCode={MULTI_SELECT_KEYS}
        minZoom={0.05}
        fitView
        fitViewOptions={FIT_VIEW}
        proOptions={PRO_OPTIONS}
        forceColorMode={theme}
        elevateEdgesOnSelect={false}
      >
        <Background gap={24} size={1} />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable style={MINIMAP_SIZE} nodeColor={minimapColour} />
        {tools === undefined && (
          <Panel position="top-right" className="canvas-tools">
            {canvasTools}
          </Panel>
        )}
        {emptyHere && canvasId !== null && <EmptySubCanvas readOnly={readOnly} />}
        {emptyHere && canvasId === null && (
          <EmptyMainCanvas readOnly={readOnly} onAddFirst={addFirstNode} onImport={props.onImport} />
        )}
      </ReactFlow>
      </BuildContext.Provider>
      </ProposalClick.Provider>
      </PathChipClick.Provider>
      {tools && createPortal(canvasTools, tools)}
    </div>
  )
}

/** Memoised: the app hands it stable handlers, so its renders for other things skip the canvas. */
export const CanvasPane = memo(CanvasView)
