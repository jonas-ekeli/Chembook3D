// What the inspector beside the canvas shows: the panel of what is selected, or the overview.

import type {
  Branch,
  Canvas,
  EnergyType,
  EnergyView,
  Group,
  Node,
  RemoteStatus,
  Settings,
  SubInvestigation,
  Transition,
} from '../api'
import type { InspectorSelection } from '../appMenus'
import type { Request } from '../commands'
import type { Show } from '../dialogs'
import type { useLocalJobs } from '../localJobs'
import { nodeName, type recordNames } from '../names'
import type { CanvasEnergy } from './Canvas'
import { NodeInspector } from './NodeInspector'
import { Overview } from './Overview'
import { BranchInspector, GroupInspector, SelectionInspector, TransitionInspector } from './PathwayInspectors'
import { SubInspector } from './SubInvestigations'

type Props = {
  // What is selected, and what the panels show of it.
  canvas: Canvas
  multiNodes: Node[]
  multiGroups: Group[]
  selectedNode: Node | undefined
  selectedGroup: Group | undefined
  selectedSub: SubInvestigation | undefined
  selectedEdge: Transition | undefined
  selectedBranch: Branch | undefined
  expanded: Set<string>
  referenceId: string | null
  settings: Settings | null
  remote: RemoteStatus | null
  localJobs: ReturnType<typeof useLocalJobs>
  canvasEnergy: CanvasEnergy
  shownView: EnergyView | null
  shownType: EnergyType
  levelLabel: string
  labels: Map<string, string>
  names: ReturnType<typeof recordNames>
  refreshKey: number
  asked: Request | null

  // What they run.
  show: Show
  reload: () => void
  fetchRecords: () => void
  setNotice: (notice: string) => void
  choose: (selection: InspectorSelection) => void
  selectNode: (id: string, centre: boolean) => void
  selectGroup: (id: string) => void
  selectBranch: (id: string) => void
  selectEdge: (id: string) => void
  goTo: (id: string) => void
  focusOn: (id: string) => void
  setCanvasId: (id: string | null) => void
  toggleGroup: (id: string) => void
  setReferenceId: (id: string) => void
  savedInInspector: (edited: string, node: Node, message?: string) => void
  cleared: () => void
  newSelectivity: (nodes: Node[], groups: Group[]) => void
  newEquilibrium: (nodes: Node[], groups: Group[]) => void
}

export function InspectorPane({
  canvas, multiNodes, multiGroups, selectedNode, selectedGroup, selectedSub, selectedEdge, selectedBranch, expanded,
  referenceId, settings, remote, localJobs, canvasEnergy, shownView, shownType, levelLabel, labels, names, refreshKey,
  asked, show, reload, fetchRecords, setNotice, choose, selectNode, selectGroup, selectBranch, selectEdge, goTo,
  focusOn, setCanvasId, toggleGroup, setReferenceId, savedInInspector, cleared, newSelectivity, newEquilibrium,
}: Props) {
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
        onSinglePoint={(ids) => show('singlePoint', ids)}
        onMerge={(pair) => show('nodeMerge', pair)}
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
          show('settings', { section: 'local' })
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
        onImport={() => show('importRequest', { targetId: selectedNode.id, files: [], position: null })}
        onDropFiles={(files) => show('importRequest', { targetId: selectedNode.id, files, position: null })}
        onRefresh={fetchRecords}
        isReference={referenceId === selectedNode.id}
        onUseAsReference={() => setReferenceId(selectedNode.id)}
        onEditNote={(noteId) => show('noteEditing', noteId ? { noteId } : { nodeId: selectedNode.id })}
        settings={settings}
        servers={remote?.enabled ? remote.servers.filter((s) => s.connected) : []}
        onIrc={() => show('ircNode', selectedNode.id)}
        onRefine={() => show('refineNode', selectedNode.id)}
        onMerge={selectedNode.kind === 'species' ? () => show('nodeMerge', [selectedNode, null]) : undefined}
        onFixMode={(job) => {
          localJobs.refresh()
          setNotice(
            `Fixing the imaginary mode of “${job.node_label}” with ${job.level} on this computer; Local jobs shows how it goes and offers Replace when it ends.`,
          )
        }}
        onSinglePoint={() => show('singlePoint', [selectedNode.id])}
        onConformerSearch={() => show('conformerNode', selectedNode.id)}
        onEditStructure={() => show('editingNode', selectedNode.id)}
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
        onSinglePoint={(ids) => show('singlePoint', ids)}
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
        onMoveTo={(ids) => show('subDialog', { kind: 'move', ids })}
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
  return inspector
}
