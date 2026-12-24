// The windows and dialogs App draws over the start page and over an investigation, from the state
// in dialogs.ts. Those tied to a place on one of the two pages are still drawn by App.

import {
  api,
  displayUnit,
  syncMessage,
  type Canvas,
  type InspectTarget,
  type Investigation,
  type LocalJob,
  type Node,
  type RemoteStatus,
  type ScanEditorTarget,
  type Settings,
  type SyncStatus,
} from '../api'
import { endLabel, type InspectorSelection } from '../appMenus'
import type { Show, Windows } from '../dialogs'
import { StericColourSetting, type StericColours } from '../display'
import type { useLive } from '../live'
import type { useLocalJobs } from '../localJobs'
import { nodeName } from '../names'
import { ArchiveWindow } from './ArchiveWindow'
import { BasisSetsDialog } from './BasisSets'
import { BatchImportDialog } from './BatchImportDialog'
import { ClaudeRequestDialog } from './ClaudeRequestDialog'
import { CloudJobsDialog } from './CloudJobsDialog'
import { ConformerSearchDialog } from './ConformerSearchDialog'
import type { DrawerPath } from './EnergyDrawer'
import { FolderPicker } from './FolderPicker'
import { ImportDialog } from './ImportDialog'
import { InspectWindow } from './InspectWindow'
import { IrcWindow } from './IrcWindow'
import { LocalJobsDialog } from './LocalJobsDialog'
import { MergeNodesDialog } from './MergeNodesDialog'
import { Modal } from './Modal'
import { NoteEditor } from './NoteEditor'
import { GroupOrderDialog } from './PathwayInspectors'
import { RefineDialog } from './RefineDialog'
import { RemoteFilesDialog } from './RemoteFilesDialog'
import { ScanEditor } from './ScanEditor'
import { SettingsDialog } from './SettingsDialog'
import { SinglePointDialog } from './SinglePointDialog'
import { StructureEditor } from './StructureEditor'
import { BoxEndDialog, MoveToDialog, NewSubDialog } from './SubInvestigations'
import { CloneDialog, ConflictDialog, LinkDialog, UpgradeDialog } from './SyncDialogs'

type Props = {
  // What the windows show.
  windows: Windows
  investigation: Investigation | null | undefined
  canvas: Canvas
  settings: Settings | null
  remote: RemoteStatus | null
  openCanvas: string | null
  stericColours: { colours: StericColours; setColours: (colours: StericColours) => void }
  localJobs: ReturnType<typeof useLocalJobs>
  claudeRequests: ReturnType<typeof useLive>['requests']
  drawerPaths: DrawerPath[]
  creating: boolean
  createProblem: { message: string; existing: string | null } | null
  shareError: string | null
  shareOrigins: boolean

  // What they run.
  show: Show
  hide: (name: keyof Windows) => void
  inspect: (targets: InspectTarget[]) => void
  openScanEditor: (targets: ScanEditorTarget[]) => void
  reload: () => void
  fetchRecords: () => void
  setError: (error: string) => void
  setNotice: (notice: string) => void
  setView: (view: 'canvas') => void
  setMulti: (ids: string[]) => void
  choose: (selection: InspectorSelection) => void
  selectNode: (id: string, centre: boolean) => void
  focusOn: (id: string) => void
  changed: (node: Node, message?: string) => void
  setSettings: (settings: Settings) => void
  setSync: (status: SyncStatus) => void
  setInvestigation: (investigation: Investigation) => void
  setShareOrigins: (origins: boolean) => void
  saveSnapshot: () => void
  closePicker: () => void
  clearCreate: () => void
  openFolder: (folder: string, force?: boolean, upgradeConfirmed?: boolean) => void
  createAt: (folder: string, name: string) => void
  cloneInto: (url: string, folder: string) => void
  keepCopy: (keep: 'this' | 'github') => void
  nextImport: () => void
  pathImported: (label: string, nodeId: string, onEdge: boolean) => void
  localImported: (job: LocalJob) => void
  openEnsemble: (text: string, label: string, method: string, charge: number, multiplicity: number) => void
}

// oxlint-disable-next-line complexity
export function AppDialogs({
  windows, investigation, canvas, settings, remote, openCanvas, stericColours, localJobs, claudeRequests,
  drawerPaths, creating, createProblem, shareError, shareOrigins, show, hide, inspect, openScanEditor, reload,
  fetchRecords, setError, setNotice, setView, setMulti, choose, selectNode, focusOn, changed, setSettings, setSync,
  setInvestigation, setShareOrigins, saveSnapshot, closePicker, clearCreate, openFolder, createAt, cloneInto,
  keepCopy, nextImport, pathImported, localImported, openEnsemble,
}: Props) {
  // Read into constants, so that the callbacks below know they are still set.
  const { noteEditing, cloning, upgrade, lockPrompt, conformerNode, importRequest } = windows
  // A free species is kept off the canvas (D69), so the Refine and Single point dialogs look there too.
  const nodeOrSpecies = (id: string) =>
    canvas.nodes.find((n) => n.id === id) ?? canvas.species.find((n) => n.id === id)
  const editedNote = noteEditing && 'noteId' in noteEditing ? canvas.notes.find((n) => n.id === noteEditing.noteId) : null
  const notedNodeId = editedNote ? editedNote.node_id : noteEditing && 'nodeId' in noteEditing ? noteEditing.nodeId : null
  const notedNode = notedNodeId ? canvas.nodes.find((n) => n.id === notedNodeId) : undefined

  return (
    <StericColourSetting value={stericColours}>
      {notedNode && (
        <NoteEditor
          note={editedNote ?? null}
          nodeId={notedNode.id}
          nodeLabel={nodeName(notedNode)}
          onClose={() => hide('noteEditing')}
          onSaved={() => {
            hide('noteEditing')
            reload()
          }}
        />
      )}
      {windows.picker && (
        <FolderPicker
          mode={windows.picker}
          onCancel={closePicker}
          onChoose={(folder, name) => (windows.picker === 'open' ? openFolder(folder) : createAt(folder, name))}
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
        <CloneDialog onCancel={() => hide('cloning')} onNext={(url, name) => show('cloning', { url, name })} />
      )}
      {cloning && cloning !== 'address' && (
        <FolderPicker
          mode="create"
          title="Where to put the investigation"
          chooseLabel="Copy from GitHub"
          initialName={cloning.name}
          onCancel={() => hide('cloning')}
          onChoose={(folder) => cloneInto(cloning.url, folder)}
        />
      )}
      {windows.linking && (
        <LinkDialog
          onCancel={() => hide('linking')}
          onLinked={(status) => {
            hide('linking')
            setSync(status)
            if (investigation) setInvestigation({ ...investigation, linked: true, sync: status })
            setNotice(syncMessage(status))
          }}
        />
      )}
      {windows.conflict && (
        <ConflictDialog conflict={windows.conflict} onCancel={() => hide('conflict')} onKeep={keepCopy} />
      )}
      {upgrade && (
        <UpgradeDialog
          folder={upgrade.folder}
          onCancel={() => hide('upgrade')}
          onUpgrade={() =>
            upgrade.again ? upgrade.again(false, true) : openFolder(upgrade.folder, false, true)
          }
        />
      )}
      {windows.ordering && canvas.groups.some((g) => g.id === windows.ordering) && (
        <GroupOrderDialog
          group={canvas.groups.find((g) => g.id === windows.ordering)!}
          nodes={canvas.nodes}
          onClose={() => hide('ordering')}
          onChanged={fetchRecords}
        />
      )}
      {lockPrompt && (
        <Modal
          title="Investigation may be open elsewhere"
          onClose={() => hide('lockPrompt')}
          actions={
            <>
              <button onClick={() => hide('lockPrompt')}>Cancel</button>
              {lockPrompt.canForce !== false && (
                <button
                  className="danger"
                  onClick={() =>
                    lockPrompt.again
                      ? lockPrompt.again(true, false)
                      : openFolder(lockPrompt.folder, true)
                  }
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
      {windows.jobs && investigation && (
        <CloudJobsDialog
          linked={investigation.linked}
          onClose={() => hide('jobs')}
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
      {windows.archiving && investigation && (
        <ArchiveWindow
          servers={remote?.servers ?? []}
          serverId={windows.archiving.server}
          runId={windows.archiving.run}
          onClose={() => hide('archiving')}
          onChanged={reload}
        />
      )}
      {windows.localJobs && investigation && (
        <LocalJobsDialog
          jobs={localJobs.jobs}
          onChanged={localJobs.refresh}
          onClose={() => hide('localJobs')}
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
            hide('localJobs')
            show('settings', { section: 'local' })
          }}
        />
      )}
      {windows.singlePoint && investigation && (
        <SinglePointDialog
          nodes={windows.singlePoint.map((id) => nodeOrSpecies(id)).filter((n): n is Node => !!n)}
          onClose={() => hide('singlePoint')}
          onStarted={(jobs) => {
            localJobs.refresh()
            const what = jobs.length === 1 ? `A single point of “${jobs[0].node_label}”` : `${jobs.length} single points`
            setNotice(
              `${what} with ${jobs[0]?.level ?? ''} started on this computer${jobs.length > 1 ? ', one after another' : ''}; Local jobs shows how ${jobs.length === 1 ? 'it goes' : 'they go'}.`,
            )
          }}
          onSettings={() => {
            hide('singlePoint')
            show('settings', { section: 'local' })
          }}
        />
      )}
      {windows.nodeMerge && investigation && (
        <MergeNodesDialog
          key={windows.nodeMerge.map((n) => n?.id).join('-')}
          nodes={windows.nodeMerge}
          candidates={canvas.species}
          onClose={() => hide('nodeMerge')}
          onMerged={(into, done) => {
            choose({ kind: 'node', id: into.id })
            reload()
            setNotice(`“${done.from.label || 'Untitled node'}” is merged into “${nodeName(into)}”.`)
          }}
        />
      )}
      {windows.refineNode && investigation && nodeOrSpecies(windows.refineNode) && (
        <RefineDialog
          key={windows.refineNode}
          node={nodeOrSpecies(windows.refineNode)!}
          onClose={() => hide('refineNode')}
          onStarted={(job) => {
            localJobs.refresh()
            setNotice(`Refining “${job.node_label}” with ${job.level} on this computer; Local jobs shows how it goes.`)
          }}
          onSettings={() => {
            hide('refineNode')
            show('settings', { section: 'local' })
          }}
        />
      )}
      {conformerNode && investigation && nodeOrSpecies(conformerNode) && (
        <ConformerSearchDialog
          key={conformerNode}
          node={nodeOrSpecies(conformerNode)!}
          onClose={() => hide('conformerNode')}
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
            hide('conformerNode')
            show('settings', { section: 'local' })
          }}
        />
      )}
      {windows.bases && (
        <BasisSetsDialog
          onClose={() => hide('bases')}
          onSelectNode={(id) => {
            setView('canvas')
            selectNode(id, true)
          }}
        />
      )}
      {windows.settings && settings && (
        <SettingsDialog
          settings={settings}
          investigation={investigation ?? null}
          onSettings={setSettings}
          onError={setError}
          onThermoSaved={(s) => {
            setSettings(s)
            if (s.thermo_scope === 'investigation') reload()
          }}
          onClose={() => hide('settings')}
          section={windows.settings.section}
        />
      )}
      {windows.sharing && (
        <Modal
          title="Share a read-only copy"
          onClose={() => hide('sharing')}
          actions={
            <>
              <button onClick={() => hide('sharing')}>Cancel</button>
              <button className="primary" disabled={windows.sharing === 'saving'} onClick={saveSnapshot}>
                {windows.sharing === 'saving' ? 'Saving…' : 'Save file'}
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
              disabled={windows.sharing === 'saving'}
              onChange={(event) => setShareOrigins(event.target.checked)}
            />
            <span>Include where each file came from (device and original path)</span>
          </label>
          {shareError && <p role="alert">{shareError}</p>}
        </Modal>
      )}
      {windows.subDialog?.kind === 'new' && (
        <NewSubDialog
          canvas={canvas}
          ids={windows.subDialog.ids}
          onClose={() => hide('subDialog')}
          onDone={(sub) => {
            hide('subDialog')
            setMulti([])
            choose({ kind: 'sub', id: sub.id })
            reload()
          }}
        />
      )}
      {windows.subDialog?.kind === 'move' && (
        <MoveToDialog
          canvas={canvas}
          ids={windows.subDialog.ids}
          onClose={() => hide('subDialog')}
          onDone={() => {
            hide('subDialog')
            setMulti([])
            reload()
          }}
        />
      )}
      {windows.boxEnd && (
        <BoxEndDialog
          canvas={canvas}
          {...windows.boxEnd}
          onClose={() => hide('boxEnd')}
          onDone={() => {
            hide('boxEnd')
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
                  hide('importRequest')
                  show('batchFolder', folder)
                }
          }
          onInspect={(paths) => {
            hide('importRequest')
            inspect(paths.map((path) => ({ path })))
          }}
          onScanEditor={(paths) => {
            hide('importRequest')
            openScanEditor(paths.map((path) => ({ path })))
          }}
        />
      )}
      {windows.remoteFiles && investigation && (
        <RemoteFilesDialog
          server={windows.remoteFiles}
          onClose={() => hide('remoteFiles')}
          onImport={({ server, paths, batch }) => {
            hide('remoteFiles')
            if (batch) show('remoteBatch', { server, paths })
            else show('importRequest', { targetId: null, files: [], position: null, remote: { server, path: paths[0] } })
          }}
          onInspect={(targets) => {
            hide('remoteFiles')
            inspect(targets)
          }}
          onScanEditor={(targets) => {
            hide('remoteFiles')
            openScanEditor(targets)
          }}
        />
      )}
      {windows.ircNode && investigation && canvas.nodes.some((n) => n.id === windows.ircNode) && (
        <IrcWindow
          key={windows.ircNode}
          node={canvas.nodes.find((n) => n.id === windows.ircNode)!}
          nodes={[...canvas.nodes, ...canvas.species]}
          settings={settings}
          linked={investigation.linked}
          onClose={() => hide('ircNode')}
          onChanged={(message) => {
            setNotice(message)
            reload()
          }}
          onShowNode={(id) => {
            hide('ircNode')
            selectNode(id, true)
          }}
          servers={remote?.servers.filter((s) => s.connected) ?? []}
        />
      )}
      {windows.editingNode &&
        investigation &&
        [...canvas.nodes, ...canvas.species].some((n) => n.id === windows.editingNode) && (
        <StructureEditor
          key={windows.editingNode}
          node={[...canvas.nodes, ...canvas.species].find((n) => n.id === windows.editingNode)!}
          nodes={[...canvas.nodes, ...canvas.species]}
          onClose={() => hide('editingNode')}
          onSaved={(saved, derived) => {
            const original = [...canvas.nodes, ...canvas.species].find((n) => n.id === windows.editingNode)
            hide('editingNode')
            changed(
              saved,
              derived ? `Saved as a new node derived from “${nodeName(original)}”.` : 'Structure saved.',
            )
          }}
        />
      )}
      {windows.scanEditing && (
        <ScanEditor
          key={windows.scanEditing.id}
          targets={windows.scanEditing.targets}
          settings={settings}
          edges={
            investigation
              ? canvas.transitions.map((t) => ({ id: t.id, name: `${endLabel(canvas, t.source_id)} → ${endLabel(canvas, t.target_id)}` }))
              : null
          }
          servers={remote?.servers.filter((s) => s.connected) ?? []}
          hidden={Boolean(importRequest)}
          onImport={(file, edge) => show('importRequest', { targetId: null, files: [file], position: null, pathEdge: edge })}
          onClose={() => hide('scanEditing')}
        />
      )}
      {windows.inspecting && (
        <InspectWindow
          key={windows.inspecting.id}
          targets={windows.inspecting.targets}
          settings={settings}
          canImport={Boolean(investigation)}
          onClose={() => hide('inspecting')}
          onScanEditor={(target) => {
            hide('inspecting')
            openScanEditor([target])
          }}
          onImport={(found) => {
            hide('inspecting')
            show('importRequest', {
              targetId: null,
              files: [],
              position: null,
              inspection: { id: found.id, name: found.name },
            })
          }}
        />
      )}
      {(windows.batchFolder || windows.remoteBatch) && investigation && (
        <BatchImportDialog
          folder={windows.batchFolder ?? ''}
          remote={windows.remoteBatch}
          nodes={[...canvas.nodes, ...canvas.species]}
          linked={investigation.linked}
          canvasId={openCanvas}
          onClose={() => {
            hide('batchFolder')
            hide('remoteBatch')
          }}
          onImported={(result, message) => {
            hide('batchFolder')
            hide('remoteBatch')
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
}
