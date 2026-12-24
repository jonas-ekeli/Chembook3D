import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import {
  api,
  formatDelta,
  geometryToXyz,
  type ComparedPoint,
  type EditorScan,
  type JoinedPath,
  type JoinRequest,
  type RemoteServer,
  type ScanEditorState,
  type ScanEditorTarget,
  type ScanPiece,
  type Settings,
  displayUnit,
} from '../api'
import { useFramePlayer } from '../framePlayer'
import { downloadBlob, errorText, fileName, hartree } from '../util'
import { FileBrowser } from './ImportDialog'
import { RemoteFilesDialog } from './RemoteFilesDialog'
import { FramePlayer } from './FramePlayer'
import { Modal } from './Modal'
import { EnergyChart } from './StepMovie'
import { Viewer3D } from './Viewer3D'

// D135: the scan editor puts several scans together into one path, as a short film is cut
// together from clips, without importing anything. The files' scans are listed and drawn on one
// chart against their scanned coordinate; the path is a strip of pieces, each a run of one scan's
// points in either direction, that can be reversed, trimmed, split, moved and removed. Adding a
// scan puts it on the right way round (another direction from the same structure goes in front,
// reversed), and files added together are chained where one starts where another ends. The
// backend joins the pieces again after every change, with the checks at each join (A80), and
// Save writes the joined path as an xyz file with its level and energies. Nothing is written
// anywhere until Save.
//
// D136: a finer scan inside the path's range is offered in place of the coarser points it
// covers (or of a stretch chosen on the energy chart); two branches whose energies cross can be
// joined at the crossing, the lower on each side; the scans' points at the coordinate shown can
// be compared, fitted onto one another; a scan numbered another way can have its atoms matched.

const COLOURS = [
  '#1f77b4',
  '#d62728',
  '#2ca02c',
  '#9467bd',
  '#ff7f0e',
  '#17becf',
  '#8c564b',
  '#e377c2',
  '#7f7f7f',
  '#bcbd22',
]

function scanName(scan: EditorScan): string {
  return scan.steps > 1 ? `${scan.file} (step ${scan.step})` : scan.file
}

/** A value of the scanned coordinate, with the decimals its unit calls for. */
function formatCoordinate(value: number, unit: string): string {
  if (unit === 'Å') return value.toFixed(3)
  if (unit === '°') return value.toFixed(1)
  return value.toFixed(2)
}

/** What a scan covers: its coordinate, from where to where, in how many points. */
function describeRange(scan: EditorScan): string {
  const first = scan.points[0]?.value ?? 0
  const last = scan.points[scan.points.length - 1]?.value ?? 0
  const points = `${scan.points.length} points`
  const span = `${formatCoordinate(first, scan.unit)} → ${formatCoordinate(last, scan.unit)} ${scan.unit}`
  return `${scan.coordinate}, ${span}, ${points}`
}

/** Whether two scans drive the same atoms, named in either direction. */
function sameAtoms(first: number[], second: number[]): boolean {
  const same = (x: number[], y: number[]) => x.length === y.length && x.every((atom, i) => atom === y[i])
  return same(first, second) || same(first, [...second].reverse())
}

/** The pieces with the one at `at` replaced by `next` (none: removed). */
function replaced(pieces: ScanPiece[], at: number, next: ScanPiece[]): ScanPiece[] {
  return [...pieces.slice(0, at), ...next, ...pieces.slice(at + 1)]
}

/** The pieces with those at `a` and `b` changed round. */
function swapped(pieces: ScanPiece[], a: number, b: number): ScanPiece[] {
  const next = [...pieces]
  next[a] = pieces[b]
  next[b] = pieces[a]
  return next
}

/** A scan's point shown instead of the path's frame, after a click on the chart. */
type Preview = { scan: string; index: number }

/** D136: the scans' points compared at the frame `at`. */
type Comparison = { at: number; points: ComparedPoint[] }

/** The scan's point at coordinate `x` (whole turns apart count the same), if it has one. */
function pointNear(scan: EditorScan, x: number): number | null {
  const turn = scan.atoms.length === 4 ? 360 : 0
  let found: number | null = null
  let closest = scan.unit === 'Å' ? 0.005 : 0.5
  for (let i = 0; i < scan.points.length; i++) {
    let distance = Math.abs(scan.points[i].value - x)
    if (turn) distance = Math.min(distance % turn, turn - (distance % turn))
    if (distance <= closest) {
      found = i
      closest = distance
    }
  }
  return found
}

/** Everything the editor holds while it is open: the files' scans, the joined path, the undo
 * lists and what is being looked at. It opens the editor on the backend and closes it again. */
function useScanSession(targets: ScanEditorTarget[]) {
  const [editor, setEditor] = useState<ScanEditorState | null>(null)
  const [path, setPath] = useState<JoinedPath | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(true)
  const [notes, setNotes] = useState<string[]>([])
  const [undo, setUndo] = useState<ScanPiece[][]>([])
  const [redo, setRedo] = useState<ScanPiece[][]>([])
  const player = useFramePlayer(path?.frames.length ?? 0)
  const { setIndex } = player
  const [zero, setZero] = useState(0)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [stretch, setStretch] = useState<[number, number] | null>(null)
  const [compared, setCompared] = useState<Comparison | null>(null)
  const opened = useRef<string | null>(null)

  const pieces = useMemo(() => path?.pieces ?? [], [path])
  const scans = useMemo(() => editor?.scans ?? [], [editor])
  const byKey = useMemo(() => new Map(scans.map((scan) => [scan.key, scan])), [scans])
  const colour = useCallback(
    (key: string) => COLOURS[Math.max(scans.findIndex((scan) => scan.key === key), 0) % COLOURS.length],
    [scans],
  )
  const frames = useMemo(() => path?.frames ?? [], [path])
  const xyzFrames = useMemo(
    () => frames.map((frame, n) => geometryToXyz(frame.geometry, `frame ${n + 1}`)),
    [frames],
  )

  /** The path after a change, joined again by the backend; the pieces `before` it go on the
   * undo list. */
  const join = useCallback(
    async (id: string, body: JoinRequest, before: ScanPiece[] | null) => {
      setBusy(true)
      try {
        const joined = await api.joinScans(id, body)
        setPath(joined)
        setNotes(joined.notes)
        setStretch(null)
        setCompared(null)
        setError(null)
        setIndex((i) => Math.min(i, Math.max(joined.frames.length - 1, 0)))
        setZero((current) => (current < joined.frames.length ? current : 0))
        if (before) {
          setUndo((lists) => [...lists, before])
          setRedo([])
        }
      } catch (err) {
        setError(errorText(err))
      } finally {
        setBusy(false)
      }
    },
    [setIndex],
  )

  useEffect(() => {
    let cancelled = false
    api.openScanEditor(targets).then(
      (found) => {
        opened.current = found.id
        if (cancelled) {
          void api.closeScanEditor(found.id)
          return
        }
        setEditor(found)
        setBusy(false)
        // Files opened together are chained where they meet (A80).
        if (found.added.length > 0) void join(found.id, { pieces: [], chain: found.added }, null)
      },
      (err: unknown) => {
        if (cancelled) return
        setError(errorText(err))
        setBusy(false)
      },
    )
    return () => {
      cancelled = true
      if (opened.current) void api.closeScanEditor(opened.current)
      opened.current = null
    }
  }, [targets, join])

  /** Lets the backend forget the editor, when the window is closed. */
  const closeOnServer = () => {
    if (opened.current) void api.closeScanEditor(opened.current)
    opened.current = null
  }

  return {
    editor,
    setEditor,
    path,
    error,
    setError,
    busy,
    setBusy,
    notes,
    setNotes,
    undo,
    setUndo,
    redo,
    setRedo,
    player,
    zero,
    setZero,
    preview,
    setPreview,
    stretch,
    setStretch,
    compared,
    setCompared,
    pieces,
    scans,
    byKey,
    colour,
    frames,
    xyzFrames,
    join,
    closeOnServer,
  }
}

type Session = ReturnType<typeof useScanSession>

/** Changing the path's pieces, and undoing and redoing those changes (also Ctrl+Z, Ctrl+Y). */
function usePathHistory(session: Session, hidden: boolean) {
  const { editor, busy, pieces, undo, setUndo, redo, setRedo, setPreview, join } = session

  const change = useCallback(
    (next: ScanPiece[], extra: Omit<JoinRequest, 'pieces'> = {}) => {
      if (!editor) return
      setPreview(null)
      void join(editor.id, { pieces: next, ...extra }, pieces)
    },
    [editor, join, pieces, setPreview],
  )

  // Neither runs while the backend still joins the path: the keys reach here when the buttons are
  // off, and the two answers could come back in the wrong order.
  const back = useCallback(() => {
    if (!editor || busy || undo.length === 0) return
    const previous = undo[undo.length - 1]
    setUndo(undo.slice(0, -1))
    setRedo((lists) => [...lists, pieces])
    void join(editor.id, { pieces: previous }, null)
  }, [editor, busy, undo, pieces, join, setUndo, setRedo])
  const forward = useCallback(() => {
    if (!editor || busy || redo.length === 0) return
    const next = redo[redo.length - 1]
    setRedo(redo.slice(0, -1))
    setUndo((lists) => [...lists, pieces])
    void join(editor.id, { pieces: next }, null)
  }, [editor, busy, redo, pieces, join, setUndo, setRedo])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (hidden) return
      const target = event.target as HTMLElement | null
      if (target && ['INPUT', 'SELECT', 'TEXTAREA'].includes(target.tagName)) return
      if (!(event.ctrlKey || event.metaKey)) return
      const key = event.key.toLowerCase()
      if (key === 'z' && !event.shiftKey) {
        event.preventDefault()
        back()
      } else if (key === 'y' || (key === 'z' && event.shiftKey)) {
        event.preventDefault()
        forward()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [back, forward, hidden])

  return { change, back, forward }
}

type PathHistory = ReturnType<typeof usePathHistory>

/** The actions on the files and their scans: adding, reading again, removing and matching the
 * atom order. */
function useScanFiles(session: Session) {
  const { editor, setEditor, pieces, join, setBusy, setError, setNotes, setPreview, setUndo, setRedo } = session
  const [adding, setAdding] = useState(false)
  const [fromServer, setFromServer] = useState<RemoteServer | null>(null)

  /** More files: their scans are listed and those that meet the path are joined on. */
  const addFiles = async (paths: string[]) => addTargets(paths.map((path) => ({ path })))
  const addTargets = async (more: ScanEditorTarget[]) => {
    if (!editor) return
    setBusy(true)
    try {
      const found = await api.addScanFiles(editor.id, more)
      setEditor(found)
      setError(null)
      if (found.problems.length === 0) setAdding(false)
      if (found.added.length > 0) await join(found.id, { pieces, chain: found.added }, pieces)
      else setBusy(false)
    } catch (err) {
      setError(errorText(err))
      setBusy(false)
    }
  }

  /** D138: every file read again (a server's copied again), for scans still running; the
   * path keeps its pieces, an end at a scan's last point following it to its new one. */
  const refresh = async () => {
    if (!editor) return
    setBusy(true)
    try {
      const found = await api.refreshScanEditor(editor.id, pieces)
      setEditor(found)
      setError(null)
      if (pieces.length > 0) await join(found.id, { pieces: found.pieces ?? pieces }, null)
      else setBusy(false)
    } catch (err) {
      setError(errorText(err))
      setBusy(false)
    }
  }

  const removeScan = async (key: string) => {
    if (!editor) return
    const next = pieces.filter((piece) => piece.scan !== key)
    try {
      await api.removeEditorScan(editor.id, key)
      setEditor({ ...editor, scans: editor.scans.filter((scan) => scan.key !== key) })
      setPreview(null)
      // Undo cannot bring back pieces of a scan that is gone.
      setUndo((lists) => lists.filter((list) => list.every((piece) => piece.scan !== key)))
      setRedo((lists) => lists.filter((list) => list.every((piece) => piece.scan !== key)))
      if (next.length !== pieces.length) void join(editor.id, { pieces: next }, null)
    } catch (err) {
      setError(errorText(err))
    }
  }

  /** D113: the scan numbered another way renumbered to the first piece's atom order. */
  const matchAtoms = async (key: string) => {
    if (!editor || !pieces[0]) return
    setBusy(true)
    try {
      const found = await api.matchEditorScan(editor.id, key, pieces[0].scan)
      setEditor(found)
      await join(found.id, { pieces }, null)
      if (found.note) setNotes([found.note])
    } catch (err) {
      setError(errorText(err))
      setBusy(false)
    }
  }

  return { adding, setAdding, fromServer, setFromServer, addFiles, addTargets, refresh, removeScan, matchAtoms }
}

type ScanFiles = ReturnType<typeof useScanFiles>

/** The ways the joined path leaves the editor: saved here, saved on a server or imported. */
function usePathExport(session: Session, onImport: ((file: File, edge: string | null) => void) | undefined) {
  const { editor, path, pieces, byKey, setError } = session
  const [edge, setEdge] = useState('')
  const [saved, setSaved] = useState<string | null>(null)

  const savedName = () => {
    const first = byKey.get(pieces[0]?.scan ?? '')
    const stem = (first?.file ?? 'scan').replace(/\.[^.]+$/, '')
    return fileName(`${stem}_joined.xyz`, 'joined_scan.xyz')
  }

  const save = () => {
    if (!path || path.frames.length === 0) return
    downloadBlob(new Blob([path.text], { type: 'chemical/x-xyz' }), savedName(), 10_000)
  }

  /** D138: the joined path written into the server terminal's directory, under the next free
   * name when one is taken; nothing there is replaced. */
  const saveToServer = async (server: RemoteServer) => {
    if (!editor || !path) return
    try {
      const done = await api.saveScanToServer(editor.id, server.id, savedName(), path.text)
      setSaved(`Saved to ${server.name} as ${done.path}${done.renamed ? ' (that name was taken)' : ''}`)
      setError(null)
    } catch (err) {
      setError(errorText(err))
    }
  }

  /** D137: the joined path imported as a scan path node, on an edge if one is chosen. */
  const importPath = () => {
    if (!path || !onImport) return
    onImport(new File([path.text], savedName(), { type: 'chemical/x-xyz' }), edge || null)
  }

  return { edge, setEdge, saved, save, saveToServer, importPath }
}

type PathExport = ReturnType<typeof usePathExport>

/** Which structure the viewer shows: a frame of the path, or a scan's point clicked on the
 * chart, and the ways back to the path. */
function useShownStructure(session: Session) {
  const { frames, player, zero, preview, byKey, setPreview, setCompared } = session

  /** Back to the path's frames, from a scan's point or a comparison. */
  const toPath = () => {
    setPreview(null)
    setCompared(null)
  }
  const show = (index: number) => {
    toPath()
    player.show(index)
  }

  const frame = frames[player.at] ?? null
  const zeroEnergy = frames[zero]?.energy ?? null
  const previewScan = preview ? byKey.get(preview.scan) : undefined
  const previewPoint = preview ? previewScan?.points[preview.index] : undefined

  return { toPath, show, frame, zeroEnergy, previewScan, previewPoint }
}

type Shown = ReturnType<typeof useShownStructure>

/** D130: the structure shown as xyz text, with where it comes from and its energy. */
function useCopyXyz(session: Session, shown: Shown) {
  const [copied, setCopied] = useState<string | null>(null)
  const { at } = session.player
  const count = session.frames.length
  const { frame, previewScan, previewPoint } = shown

  const copyXyz = async () => {
    let rows = frame?.geometry
    let comment = ''
    if (previewScan && previewPoint) {
      rows = previewPoint.geometry
      comment = `${scanName(previewScan)}, point ${previewPoint.number}`
      if (previewPoint.energy !== null) comment += `, E = ${previewPoint.energy} Eh`
    } else if (frame) {
      comment = `joined scan, frame ${at + 1} of ${count}, ${frame.source}`
      if (frame.energy !== null) comment += `, E = ${frame.energy} Eh`
    }
    if (!rows) return
    try {
      await navigator.clipboard.writeText(geometryToXyz(rows, comment))
      setCopied(previewPoint ? `Copied point ${previewPoint.number}` : `Copied frame ${at + 1}`)
    } catch {
      setCopied('The browser did not allow copying')
    }
  }
  useEffect(() => {
    if (!copied) return
    const timer = setTimeout(() => setCopied(null), 2500)
    return () => clearTimeout(timer)
  }, [copied])

  return { copied, copyXyz }
}

type CopyXyz = ReturnType<typeof useCopyXyz>

/** The buttons in the window's title bar: undo and redo, the ways out for the path, close. */
function TitleActions({
  session,
  history,
  exported,
  servers,
  edges,
  canImport,
  onClose,
}: {
  session: Session
  history: PathHistory
  exported: PathExport
  servers: RemoteServer[]
  edges: { id: string; name: string }[] | null
  /** Whether there is somewhere to import the path to. */
  canImport: boolean
  onClose: () => void
}) {
  const { busy, undo, redo, path } = session
  const canSave = Boolean(path && path.frames.length >= 2 && !path.blocked)
  return (
    <>
      <button onClick={history.back} disabled={busy || undo.length === 0} title="Undo the last change to the path (Ctrl+Z)">
        Undo
      </button>
      <button onClick={history.forward} disabled={busy || redo.length === 0} title="Redo (Ctrl+Y)">
        Redo
      </button>
      <button
        onClick={exported.save}
        disabled={!canSave}
        title="Save the joined path as an xyz file with its level, energies and where each structure came from"
      >
        Save as…
      </button>
      {servers
        .filter((server) => server.cwd)
        .map((server) => (
          <button
            key={server.id}
            onClick={() => void exported.saveToServer(server)}
            disabled={!canSave}
            title={`Save the joined path into ${server.name}'s current directory ${server.cwd}; a file already there is never replaced (the next free name, _v2)`}
          >
            Save to {server.name}
          </button>
        ))}
      {edges && canImport && (
        <>
          <select
            aria-label="Show the imported path on"
            value={exported.edge}
            onChange={(event) => exported.setEdge(event.target.value)}
            title="An edge to show the imported path on as a chip, its box off the canvas (D121)"
          >
            <option value="">As a node on the canvas</option>
            {edges.map((edge) => (
              <option key={edge.id} value={edge.id}>
                On the edge {edge.name}
              </option>
            ))}
          </select>
          <button
            onClick={exported.importPath}
            disabled={!canSave}
            title="Import the joined path into the investigation as a scan path node at its own level; its energies stay on its own chart and never enter profiles, the energy table or analyses"
          >
            Import…
          </button>
        </>
      )}
      <button className="primary" onClick={onClose}>
        Close
      </button>
    </>
  )
}

/** The list of the files' scans, with the buttons that add files and join scans. */
function ScanList({
  session,
  files,
  change,
  servers,
}: {
  session: Session
  files: ScanFiles
  change: PathHistory['change']
  servers: RemoteServer[]
}) {
  const { editor, scans, pieces, busy, colour } = session
  const onPath = new Set(pieces.map((piece) => piece.scan))
  return (
    <section className="scan-list" aria-label="Scans">
      <ScanListHead session={session} files={files} change={change} servers={servers} />
      {/* Kept while hidden, so it opens again in the folder last used. */}
      <div className="scan-add" hidden={!files.adding}>
        <FileBrowser
          onPick={(path) => void files.addFiles([path])}
          matching={{
            label: (n) => `Add the ${n} matching files`,
            title: 'Add every file the filter matches; those that meet the path are joined on',
            onPick: (paths) => void files.addFiles(paths),
          }}
        />
      </div>
      {scans.length === 0 && !files.adding && (
        <p className="muted small">No scans yet: add the output files of one or more scans.</p>
      )}
      <ul aria-label="Scans in the editor">
        {scans.map((scan) => (
          <li key={scan.key} className={onPath.has(scan.key) ? 'on-path' : undefined}>
            <span className="scan-swatch" style={{ background: colour(scan.key) }} />
            <ScanDescription scan={scan} />
            <div className="scan-actions">
              <button
                className="small"
                disabled={busy}
                onClick={() => change(pieces, { add: scan.key })}
                title="Put the whole scan on the path where it meets it, the right way round"
              >
                Add to path
              </button>
              <button
                className="small"
                aria-label={`Remove ${scanName(scan)}`}
                title="Take this scan out of the editor (and off the path)"
                onClick={() => void files.removeScan(scan.key)}
              >
                ✕
              </button>
            </div>
          </li>
        ))}
      </ul>
      {editor && editor.crossings.length > 0 && (
        <Crossings crossings={editor.crossings} session={session} change={change} />
      )}
    </section>
  )
}

/** The scan list's heading and the buttons that act on the whole list. */
function ScanListHead({
  session,
  files,
  change,
  servers,
}: {
  session: Session
  files: ScanFiles
  change: PathHistory['change']
  servers: RemoteServer[]
}) {
  const { scans, pieces, busy } = session
  const onPath = new Set(pieces.map((piece) => piece.scan))
  const unused = scans.filter((scan) => !onPath.has(scan.key)).map((scan) => scan.key)
  return (
    <div className="scan-list-head">
      <h3>Scans</h3>
      <button className="small" onClick={() => files.setAdding(!files.adding)} aria-expanded={files.adding}>
        Add files…
      </button>
      {servers.map((server) => (
        <button
          key={server.id}
          className="small"
          disabled={busy}
          onClick={() => files.setFromServer(server)}
          title={`Pick scans in ${server.name}'s current directory; they are copied down, nothing changes there`}
        >
          Add from {server.name}…
        </button>
      ))}
      {scans.length > 0 && (
        <button
          className="small"
          disabled={busy}
          onClick={() => void files.refresh()}
          title="Read every file again (a server's copied again), for scans still running; the path keeps its pieces"
        >
          Refresh
        </button>
      )}
      {unused.length > 1 && (
        <button
          className="small"
          disabled={busy}
          onClick={() => change(pieces, { chain: unused })}
          title="Join on every scan that starts or ends where the path does"
        >
          Join where they meet
        </button>
      )}
    </div>
  )
}

/** What one scan in the list is: name, range, level, and anything wrong with its file. */
function ScanDescription({ scan }: { scan: EditorScan }) {
  return (
    <div className="scan-about">
      <div title={scan.path}>
        <strong>{scanName(scan)}</strong>
        {scan.joined && <span className="muted"> · joined scan</span>}
      </div>
      <div className="small">
        {describeRange(scan)}
        {scan.found_by === 'structures' && (
          <span
            className="muted"
            title="The file does not name the scanned coordinate; this one changes by the most even steps"
          >
            {' '}
            (found from the structures)
          </span>
        )}
      </div>
      <div className="small muted">
        {scan.level}
        {scan.server_name ? ` · on ${scan.server_name}` : ''}
      </div>
      {scan.left_out > 0 && (
        <div className="small warning">
          {scan.left_out === 1
            ? '1 point did not converge and is left out'
            : `${scan.left_out} points did not converge and are left out`}
        </div>
      )}
      {!scan.ended && <div className="small warning">The job did not end normally (still running?)</div>}
      {scan.restarted && (
        <div
          className="small warning"
          title="The file holds the scan a second time (a copy of a running job, or a job read in twice); the second run is left out"
        >
          The scan starts again later in the file; only its first run is read
        </div>
      )}
      {scan.renumbered && <div className="small muted">Atoms renumbered to match {scan.renumbered}</div>}
    </div>
  )
}

/** Pairs of scans whose energies cross, each with a button to join the lower branches. */
function Crossings({
  crossings,
  session,
  change,
}: {
  crossings: ScanEditorState['crossings']
  session: Session
  change: PathHistory['change']
}) {
  return (
    <div className="scan-crossings" aria-label="Branches that cross">
      <h4 className="small">Branches that cross</h4>
      <ul className="small">
        {crossings.map((crossing) => (
          <li key={`${crossing.a}|${crossing.b}`}>
            {crossing.text}{' '}
            <button
              className="small"
              disabled={session.busy}
              onClick={() => change(session.pieces, { crossing })}
              title="Join the lower branch on each side of the crossing into one path, in place of these scans' pieces; nothing is drawn in between"
            >
              Join at the crossing
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** The strip of pieces the path is made of, with notes and the finer scans on offer. */
function PathStrip({
  session,
  change,
  frame,
}: {
  session: Session
  change: PathHistory['change']
  frame: Shown['frame']
}) {
  const { pieces, byKey, notes, path } = session
  return (
    <section className="scan-strip" aria-label="Path">
      <h3>Path</h3>
      {pieces.length === 0 && (
        <p className="muted small">Add a scan to start the path; the next one goes on where it meets it.</p>
      )}
      <ol>
        {pieces.map((piece, index) => {
          const scan = byKey.get(piece.scan)
          if (!scan) return null
          return (
            <PieceItem
              key={`${index}:${piece.scan}:${piece.first}:${piece.last}`}
              scan={scan}
              piece={piece}
              index={index}
              inside={frame && frame.piece === index ? frame.index : null}
              session={session}
              change={change}
            />
          )
        })}
      </ol>
      {notes.map((note) => (
        <p key={note} className="muted small" role="status">
          {note}
        </p>
      ))}
      {path && path.offers.length > 0 && <FinerScans offers={path.offers} session={session} change={change} />}
    </section>
  )
}

type PieceProps = {
  scan: EditorScan
  piece: ScanPiece
  /** The piece's place in the path, from 0. */
  index: number
  session: Session
  change: PathHistory['change']
}

/** One piece of the path: the scan it comes from, its end points and what can be done to it. */
function PieceItem({
  inside,
  ...props
}: PieceProps & {
  /** The scan's point the player shows, when that frame is in this piece. */
  inside: number | null
}) {
  const { scan, piece, index, session } = props
  return (
    <li style={{ borderColor: session.colour(piece.scan) }} aria-label={`Piece ${index + 1}`}>
      <div className="piece-name" title={scan.path}>
        {scanName(scan)}
      </div>
      <PieceEnds {...props} />
      <PieceButtons {...props} inside={inside} />
    </li>
  )
}

/** The first and last point of a piece, typed as point numbers counted from 1. */
function PieceEnds({ scan, piece, index, session, change }: PieceProps) {
  const last = scan.points.length - 1
  const setEnd = (end: 'first' | 'last', typed: string) => {
    const point = Number(typed) - 1
    const other = end === 'first' ? piece.last : piece.first
    if (Number.isInteger(point) && point >= 0 && point <= last && point !== other) {
      change(replaced(session.pieces, index, [{ ...piece, [end]: point }]))
    }
  }
  return (
    <div className="piece-range small">
      <label>
        from{' '}
        <input
          type="number"
          aria-label="First point"
          min={1}
          max={last + 1}
          defaultValue={piece.first + 1}
          onBlur={(event) => setEnd('first', event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') setEnd('first', event.currentTarget.value)
          }}
        />
      </label>{' '}
      {piece.last < piece.first ? '←' : '→'}{' '}
      <label>
        to{' '}
        <input
          type="number"
          aria-label="Last point"
          min={1}
          max={last + 1}
          defaultValue={piece.last + 1}
          onBlur={(event) => setEnd('last', event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') setEnd('last', event.currentTarget.value)
          }}
        />
      </label>{' '}
      <span className="muted">of {last + 1}</span>
    </div>
  )
}

/** Reverse, move, split and remove one piece. */
function PieceButtons({ piece, index, session, change, inside }: PieceProps & { inside: number | null }) {
  const { pieces, busy } = session
  const canSplit = inside !== null && inside !== piece.first && inside !== piece.last
  return (
    <div className="piece-actions">
      <button
        className="small"
        aria-label="Reverse"
        title="Run this piece the other way"
        disabled={busy}
        onClick={() => change(replaced(pieces, index, [{ ...piece, first: piece.last, last: piece.first }]))}
      >
        ⇄
      </button>
      <button
        className="small"
        aria-label="Move earlier"
        disabled={busy || index === 0}
        onClick={() => change(swapped(pieces, index - 1, index))}
      >
        ◀
      </button>
      <button
        className="small"
        aria-label="Move later"
        disabled={busy || index === pieces.length - 1}
        onClick={() => change(swapped(pieces, index, index + 1))}
      >
        ▶
      </button>
      <button
        className="small"
        disabled={busy || !canSplit}
        title={
          canSplit
            ? 'Split this piece at the frame the player shows'
            : 'Step the player to a frame inside this piece to split it there'
        }
        onClick={() =>
          inside !== null && change(replaced(pieces, index, [{ ...piece, last: inside }, { ...piece, first: inside }]))
        }
      >
        Split here
      </button>
      <button
        className="small"
        aria-label="Remove from the path"
        disabled={busy}
        onClick={() => change(replaced(pieces, index, []))}
      >
        ✕
      </button>
    </div>
  )
}

/** Finer scans that can take the place of coarser points, or of the stretch chosen on the
 * energy chart. */
function FinerScans({
  offers,
  session,
  change,
}: {
  offers: JoinedPath['offers']
  session: Session
  change: PathHistory['change']
}) {
  const { pieces, busy, stretch } = session
  return (
    <ul className="scan-offers small" aria-label="Finer scans">
      {offers.map((offer) => (
        <li key={offer.scan}>
          <button
            className="small"
            disabled={busy}
            onClick={() => change(pieces, { replace: offer.scan, between: stretch })}
            title={
              stretch
                ? 'Put its points in place of the frames chosen on the energy chart'
                : `Put its points in place of the ${offer.replaced} coarser ones they cover`
            }
          >
            {offer.text}
            {stretch ? `, in frames ${stretch[0] + 1}–${stretch[1] + 1}` : ''}
          </button>
        </li>
      ))}
    </ul>
  )
}

/** Why the pieces cannot be saved as one path, if so, and remarks on their levels of theory. */
function PathProblems({ session, files }: { session: Session; files: ScanFiles }) {
  const { path, busy } = session
  return (
    <>
      {path?.blocked && (
        <p role="alert">
          {path.blocked}{' '}
          {path.mismatch && (
            <button
              className="small"
              disabled={busy}
              onClick={() => void files.matchAtoms(path.mismatch!)}
              title="Renumber that scan's atoms to the first piece's order, matched where the two meet (as Match atoms does for an edge)"
            >
              Match its atoms
            </button>
          )}
        </p>
      )}
      {path?.level_notes.map((note) => (
        <p key={note} className="muted small">
          {note}
        </p>
      ))}
    </>
  )
}

/** The structures the viewer draws: the compared points over one another, else the point
 * clicked on the chart, else the path's last frame (the player then picks the frame). */
function viewerModels(session: Session, previewPoint: Shown['previewPoint']) {
  const { compared, colour, xyzFrames } = session
  if (compared) {
    return compared.points.map((point) => ({
      xyz: geometryToXyz(point.geometry, 'point'),
      colour: colour(point.scan),
    }))
  }
  if (previewPoint) return [{ xyz: geometryToXyz(previewPoint.geometry, 'point') }]
  return [{ xyz: xyzFrames[session.frames.length - 1] }]
}

/** The 3D viewer and, beside it, the player, facts about the structure and the energy chart. */
function StructureView({
  session,
  shown,
  clipboard,
  settings,
}: {
  session: Session
  shown: Shown
  clipboard: CopyXyz
  settings: Settings | null
}) {
  const { player, compared, xyzFrames, frames } = session
  const count = frames.length
  const still = shown.previewPoint || compared || count === 0
  return (
    <div className="inspect-view">
      <Viewer3D
        models={viewerModels(session, shown.previewPoint)}
        trajectory={still ? null : { frames: xyzFrames, index: player.at }}
      />
      <div className="inspect-side step-movie">
        {count > 1 && <FramePlayer player={player} label="Frame" noun="frame" onUse={shown.toPath} />}
        <StructureFacts session={session} shown={shown} settings={settings} />
        <StructureButtons session={session} shown={shown} clipboard={clipboard} />
        {compared && <ComparedPoints compared={compared} session={session} settings={settings} />}
        <TopOfPath session={session} shown={shown} settings={settings} />
        {count > 1 && <PathEnergies session={session} shown={shown} settings={settings} />}
        <JoinChecks session={session} shown={shown} />
      </div>
    </div>
  )
}

/** One line about the structure shown: where it comes from, its coordinate and energy. */
function StructureFacts({ session, shown, settings }: { session: Session; shown: Shown; settings: Settings | null }) {
  const { path, zero, setPreview, player } = session
  const { frame, zeroEnergy, previewScan, previewPoint } = shown
  const { unit } = displayUnit(settings)
  if (previewScan && previewPoint) {
    return (
      <p className="step-info small" aria-label="Structure shown">
        {scanName(previewScan)}, point {previewPoint.number} of {previewScan.points.length} ·{' '}
        {formatCoordinate(previewPoint.value, previewScan.unit)} {previewScan.unit} ·{' '}
        <span className="mono">E = {hartree(previewPoint.energy)}</span>{' '}
        <button className="link small" onClick={() => setPreview(null)}>
          Back to the path
        </button>
      </p>
    )
  }
  if (!frame || !path) return null
  return (
    <p className="step-info small" aria-label="Frame shown">
      Frame {player.at + 1} of {session.frames.length} · {frame.source} ·{' '}
      {path.axis === 'coordinate'
        ? `${formatCoordinate(frame.x, path.unit)} ${path.unit}`
        : `${frame.x.toFixed(2)} ${path.unit} along the path`}
      {' · '}
      <span className="mono">E = {hartree(frame.energy)}</span>
      {frame.energy !== null && zeroEnergy !== null && (
        <>
          {' · '}
          <span className="mono">
            ΔE = {formatDelta(frame.energy - zeroEnergy, settings)} {unit}
          </span>{' '}
          <span className="muted">to frame {zero + 1}</span>
        </>
      )}
    </p>
  )
}

/** Copy the structure, compare the scans at its coordinate, or measure energies from it. */
function StructureButtons({ session, shown, clipboard }: { session: Session; shown: Shown; clipboard: CopyXyz }) {
  const { editor, path, scans, player, zero, setZero, compared, setCompared, setPreview, setError } = session
  const { at, setPlaying } = player
  const count = session.frames.length
  const { frame, previewPoint } = shown

  /** Every scan's point at the coordinate shown, fitted onto the path's frame. */
  const compare = async () => {
    if (!editor || !frame || !path || path.axis !== 'coordinate') return
    const points = [{ scan: frame.scan, index: frame.index }]
    for (const scan of scans) {
      if (scan.key === frame.scan || !sameAtoms(scan.atoms, path.atoms)) continue
      const i = pointNear(scan, frame.x)
      if (i !== null) points.push({ scan: scan.key, index: i })
    }
    try {
      setCompared({ at, points: await api.compareScanPoints(editor.id, points) })
      setPlaying(false)
      setPreview(null)
    } catch (err) {
      setError(errorText(err))
    }
  }

  return (
    <div className="inspect-copy">
      <button className="small" onClick={() => void clipboard.copyXyz()} title="Copy the structure shown as xyz text">
        Copy XYZ
      </button>
      {!previewPoint && path?.axis === 'coordinate' && count > 0 && (
        <button
          className="small"
          onClick={() => (compared ? setCompared(null) : void compare())}
          aria-pressed={Boolean(compared)}
          title="Overlay every scan's point at this coordinate, fitted onto the frame shown"
        >
          {compared ? 'Stop comparing' : 'Compare scans here'}
        </button>
      )}
      {!previewPoint && count > 0 && (
        <button
          className="small"
          disabled={at === zero}
          onClick={() => setZero(at)}
          title="Measure ΔE from this frame (for instance the TS)"
        >
          Set as zero
        </button>
      )}
      {clipboard.copied && (
        <span className="muted small" role="status">
          {clipboard.copied}
        </span>
      )}
    </div>
  )
}

/** The scans' points at the coordinate shown: how far each is from the path's frame, in
 * structure and energy. */
function ComparedPoints({
  compared,
  session,
  settings,
}: {
  compared: Comparison
  session: Session
  settings: Settings | null
}) {
  const { byKey, colour } = session
  const { unit } = displayUnit(settings)
  return (
    <ul className="scan-compared small" aria-label="Compared points">
      {compared.points.map((entry, position) => {
        const scan = byKey.get(entry.scan)
        const point = scan?.points[entry.index]
        const base = compared.points[0]?.energy ?? null
        return (
          <li key={`${entry.scan}:${entry.index}`}>
            <span className="scan-swatch" style={{ background: colour(entry.scan) }} />
            {scan ? scanName(scan) : entry.scan}, point {point?.number ?? entry.index + 1}
            {position === 0 ? ' (the frame shown)' : ''}
            {position > 0 && entry.rmsd !== null && ` · ${entry.rmsd.toFixed(2)} Å apart`}
            {position > 0 && entry.energy !== null && base !== null && (
              <span className="mono">
                {' '}
                · ΔE {formatDelta(entry.energy - base, settings)} {unit}
              </span>
            )}
          </li>
        )
      })}
      {compared.points.length === 1 && <li className="muted">No other scan has a point at this coordinate.</li>}
    </ul>
  )
}

/** Where the path's highest frame is and how far it is above the first. */
function TopOfPath({ session, shown, settings }: { session: Session; shown: Shown; settings: Settings | null }) {
  const { path, frames } = session
  const top = path?.top ?? null
  const topEnergy = top !== null ? frames[top]?.energy : null
  const firstEnergy = frames[0]?.energy ?? null
  if (top === null || topEnergy == null || firstEnergy === null) return null
  const { unit } = displayUnit(settings)
  return (
    <p className="small" aria-label="Top of the path">
      Top at frame {top + 1}:{' '}
      <span className="mono">
        {formatDelta(topEnergy - firstEnergy, settings)} {unit}
      </span>{' '}
      above the first frame{' '}
      <button className="link small" onClick={() => shown.show(top)}>
        Show
      </button>
    </p>
  )
}

/** The path's energy chart; dragging across it chooses the stretch a finer scan replaces. */
function PathEnergies({ session, shown, settings }: { session: Session; shown: Shown; settings: Settings | null }) {
  const { path, frames, player, stretch, setStretch } = session
  const { unit } = displayUnit(settings)
  return (
    <>
      <EnergyChart
        items={frames.map((frame, n) => ({ n, energy: frame.energy, removed: false, spike: false }))}
        cuts={[]}
        at={player.at}
        last={shown.zeroEnergy}
        unit={unit}
        settings={settings}
        selected={stretch}
        onPick={shown.show}
        onSelect={(a, b) => setStretch(a === b ? null : [Math.min(a, b), Math.max(a, b)])}
      />
      {path && path.offers.length > 0 && (
        <p className="muted small">
          {stretch ? (
            <>
              Frames {stretch[0] + 1}–{stretch[1] + 1} chosen for a finer scan.{' '}
              <button className="link small" onClick={() => setStretch(null)}>
                Clear
              </button>
            </>
          ) : (
            'Drag across the energy chart to replace only that stretch with a finer scan.'
          )}
        </p>
      )}
    </>
  )
}

/** The checks at each join, each a link to its frame. */
function JoinChecks({ session, shown }: { session: Session; shown: Shown }) {
  const { path } = session
  if (!path) return null
  const count = session.frames.length
  const warnings = path.marks.filter((mark) => mark.warning)
  return (
    <>
      {path.marks.length > 0 && (
        <ul className="scan-marks small" aria-label="Joins and checks">
          {path.marks.map((mark, k) => (
            <li key={k} className={mark.warning ? 'warning' : undefined}>
              <button className="link" onClick={() => shown.show(Math.min(mark.at, count - 1))}>
                {mark.warning ? '⚠' : '✓'} frame {mark.at + 1}
              </button>{' '}
              {mark.text}
            </li>
          ))}
        </ul>
      )}
      {count > 1 && path.joins.length > 0 && warnings.length === 0 && (
        <p className="muted small">Every join is continuous.</p>
      )}
    </>
  )
}

/** D135: the window that puts one or more scans together into one path: the list of scans with
 * their chart, the strip of pieces the path is made of, and the path's structures and energies.
 * Nothing is written until the path is saved or imported. */
export function ScanEditor({
  targets,
  settings,
  edges = null,
  servers = [],
  hidden = false,
  onImport,
  onClose,
}: {
  /** The files to open with; more are added in the window. */
  targets: ScanEditorTarget[]
  settings: Settings | null
  /** D137: the open investigation's edges, to show an imported path on; null with none open. */
  edges?: { id: string; name: string }[] | null
  /** D138: the logged-in servers, to add files from and save to. */
  servers?: RemoteServer[]
  /** Kept with its path while the import dialog is open over it. */
  hidden?: boolean
  onImport?: (file: File, edge: string | null) => void
  onClose: () => void
}) {
  const session = useScanSession(targets)
  const history = usePathHistory(session, hidden)
  const files = useScanFiles(session)
  const exported = usePathExport(session, onImport)
  const shown = useShownStructure(session)
  const clipboard = useCopyXyz(session, shown)
  const { editor, path, error, busy, player, preview, setPreview } = session
  const { unit, factor } = displayUnit(settings)

  const close = () => {
    session.closeOnServer()
    onClose()
  }

  if (hidden) return null
  return (
    <Modal
      title="Scan editor"
      onClose={close}
      wide
      actions={
        <TitleActions
          session={session}
          history={history}
          exported={exported}
          servers={servers}
          edges={edges}
          canImport={Boolean(onImport)}
          onClose={close}
        />
      }
    >
      <div className="scan-editor" aria-label="Scan editor">
        {error && <p role="alert">{error}</p>}
        {exported.saved && <p className="muted small">{exported.saved}</p>}
        {files.fromServer && (
          <RemoteFilesDialog
            server={files.fromServer}
            onClose={() => files.setFromServer(null)}
            onAdd={(found) => {
              files.setFromServer(null)
              void files.addTargets(found)
            }}
          />
        )}
        {!editor && busy && <p className="muted">Reading the files…</p>}
        {editor && (
          <>
            {editor.problems.map((problem) => (
              <p key={problem.path} className="warning small">
                {problem.problem}
              </p>
            ))}
            <div className="scan-editor-top">
              <ScanList session={session} files={files} change={history.change} servers={servers} />
              <ScanChart
                scans={session.scans}
                path={path}
                pathScan={session.pieces[0]?.scan ?? null}
                colour={session.colour}
                at={preview ? null : player.at}
                preview={preview}
                zeroEnergy={shown.zeroEnergy}
                factor={factor}
                unit={unit}
                onPoint={(point) => {
                  player.setPlaying(false)
                  setPreview(point)
                }}
                onFrame={shown.show}
              />
            </div>
            <PathStrip session={session} change={history.change} frame={shown.frame} />
            <PathProblems session={session} files={files} />
            {(session.frames.length > 0 || shown.previewPoint) && (
              <StructureView session={session} shown={shown} clipboard={clipboard} settings={settings} />
            )}
            <p className="muted small">
              Read without importing: nothing is written to the investigation or to the files until Save
              {path?.level ? ` · ${path.level}` : ''}.
            </p>
          </>
        )}
      </div>
    </Modal>
  )
}

/** The chart's size and margins, in its own SVG units. */
const CHART = { width: 520, height: 220, left: 46, right: 8, top: 8, bottom: 28 }

/** A point on the chart: its place in its scan or in the path, its coordinate and its ΔE. */
type Dot = { i: number; x: number; y: number }

/** One scan's points on the chart. */
type ScanLine = { scan: EditorScan; points: Dot[] }

/** The points that have an energy, as ΔE to `zeroAt` in the unit that `factor` converts to. */
function toDots(items: { x: number; energy: number | null }[], zeroAt: number | undefined, factor: number): Dot[] {
  return items.flatMap((item, i) =>
    item.energy === null || zeroAt === undefined ? [] : [{ i, x: item.x, y: (item.energy - zeroAt) * factor }],
  )
}

/** Each energy group's zero: the path's zero for its group, else its lowest point. */
function energyZeros(scans: EditorScan[], group: string | undefined, zeroEnergy: number | null) {
  const zeros = new Map<string, number>()
  for (const scan of scans) {
    for (const point of scan.points) {
      if (point.energy === null) continue
      const known = zeros.get(scan.energy_group)
      if (known === undefined || point.energy < known) zeros.set(scan.energy_group, point.energy)
    }
  }
  if (group && zeroEnergy !== null) zeros.set(group, zeroEnergy)
  return zeros
}

/** What the chart draws: the scans along its coordinate, the path, and how many scans are left
 * out because they drive another coordinate. */
function chartData(
  scans: EditorScan[],
  path: JoinedPath | null,
  pathScan: string | null,
  zeroEnergy: number | null,
  factor: number,
) {
  const axisAtoms = path && path.axis === 'coordinate' && path.atoms.length ? path.atoms : (scans[0]?.atoms ?? [])
  const drawn = scans.filter((scan) => sameAtoms(scan.atoms, axisAtoms))
  // D167: scans are drawn by energy group (one level of theory, a basis set read from the
  // checkpoint going with the file that names it), not by their level's label.
  const group = (path && scans.find((scan) => scan.key === pathScan)?.energy_group) || drawn[0]?.energy_group
  const zeros = energyZeros(drawn, group, zeroEnergy)
  const showPath =
    path !== null && path.axis === 'coordinate' && sameAtoms(path.atoms, axisAtoms) && path.frames.length > 1
  const lines: ScanLine[] = drawn.map((scan) => ({
    scan,
    points: toDots(
      scan.points.map((point) => ({ x: point.value, energy: point.energy })),
      zeros.get(scan.energy_group),
      factor,
    ),
  }))
  const pathPoints = showPath && group ? toDots(path.frames, zeros.get(group), factor) : []
  return { drawn, other: scans.length - drawn.length, group, lines, pathPoints }
}

/** The ranges of the dots and the functions that place a coordinate and a ΔE in the SVG. */
function chartScale(dots: Dot[]) {
  const { width, height, left, right, top, bottom } = CHART
  const xs = dots.map((dot) => dot.x)
  const ys = dots.map((dot) => dot.y)
  const [xMin, xMax] = [Math.min(...xs), Math.max(...xs)]
  const [yMin, yMax] = [Math.min(...ys), Math.max(...ys)]
  const toX = (x: number) => left + ((x - xMin) / (xMax - xMin || 1)) * (width - left - right)
  const toY = (y: number) => top + ((yMax - y) / (yMax - yMin || 1)) * (height - top - bottom)
  return { xMin, xMax, yMin, yMax, toX, toY }
}

type ChartScale = ReturnType<typeof chartScale>

/** The dot nearest to a place in the SVG, within reach of a click; `scan` is absent for a
 * frame of the path. */
function nearestDot(
  pointerX: number,
  pointerY: number,
  pathPoints: Dot[],
  lines: ScanLine[],
  { toX, toY }: ChartScale,
) {
  let best: { distance: number; scan?: string; i: number } | null = null
  for (const dot of pathPoints) {
    const distance = Math.hypot(toX(dot.x) - pointerX, toY(dot.y) - pointerY)
    if (!best || distance < best.distance) best = { distance, i: dot.i }
  }
  for (const line of lines) {
    for (const dot of line.points) {
      const distance = Math.hypot(toX(dot.x) - pointerX, toY(dot.y) - pointerY) + 0.5 // the path wins a tie
      if (!best || distance < best.distance) best = { distance, scan: line.scan.key, i: dot.i }
    }
  }
  if (!best || best.distance > 14) return null
  return best
}

/** Every scan on one chart: x is the scanned coordinate (the path's, or the first scan's), y is
 * ΔE to the path's zero (another level against its own lowest point, dashed). A click shows the
 * nearest point's structure, or the path's frame; the path is drawn bold on top. */
function ScanChart({
  scans,
  path,
  pathScan,
  colour,
  at,
  preview,
  zeroEnergy,
  factor,
  unit,
  onPoint,
  onFrame,
}: {
  scans: EditorScan[]
  path: JoinedPath | null
  /** The scan of the path's first piece, whose energy group the path is in. */
  pathScan: string | null
  colour: (key: string) => string
  at: number | null
  preview: Preview | null
  zeroEnergy: number | null
  factor: number
  unit: string
  onPoint: (point: Preview) => void
  onFrame: (index: number) => void
}) {
  const svg = useRef<SVGSVGElement>(null)
  const { drawn, other, group, lines, pathPoints } = chartData(scans, path, pathScan, zeroEnergy, factor)
  const all = [...lines.flatMap((line) => line.points), ...pathPoints]
  if (all.length < 2) {
    return <div className="scan-chart muted small">The chart shows the scans once they have points with energies.</div>
  }
  const { width, height } = CHART
  const scale = chartScale(all)
  const { toX, toY } = scale
  const nearest = (event: PointerEvent<SVGSVGElement>) => {
    const box = svg.current?.getBoundingClientRect()
    if (!box) return
    const pointerX = ((event.clientX - box.left) / box.width) * width
    const pointerY = ((event.clientY - box.top) / box.height) * height
    const best = nearestDot(pointerX, pointerY, pathPoints, lines, scale)
    if (!best) return
    if (best.scan) onPoint({ scan: best.scan, index: best.i })
    else onFrame(best.i)
  }
  const polyline = (points: Dot[]) => points.map((dot) => `${toX(dot.x).toFixed(1)},${toY(dot.y).toFixed(1)}`).join(' ')
  const shownFrame = at !== null ? pathPoints.find((dot) => dot.i === at) : undefined
  const shownPoint = preview
    ? lines.find((line) => line.scan.key === preview.scan)?.points.find((dot) => dot.i === preview.index)
    : undefined
  return (
    <div className="scan-chart">
      <svg
        ref={svg}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Scans by coordinate"
        onPointerUp={nearest}
      >
        <ChartAxes scale={scale} first={drawn[0]} unit={unit} />
        {lines.map(({ scan, points }) => (
          <g key={scan.key} stroke={colour(scan.key)} fill={colour(scan.key)}>
            <polyline
              points={polyline(points)}
              fill="none"
              strokeWidth={1.2}
              strokeDasharray={group && scan.energy_group !== group ? '4 3' : undefined}
              opacity={0.75}
            />
            {points.map((dot) => (
              <circle key={dot.i} cx={toX(dot.x)} cy={toY(dot.y)} r={2.2} stroke="none" />
            ))}
          </g>
        ))}
        {pathPoints.length > 1 && (
          <polyline points={polyline(pathPoints)} fill="none" stroke="var(--text)" strokeWidth={2.4} />
        )}
        {shownFrame && (
          <circle cx={toX(shownFrame.x)} cy={toY(shownFrame.y)} r={5} fill="none" stroke="var(--text)" strokeWidth={2} />
        )}
        {shownPoint && (
          <circle
            cx={toX(shownPoint.x)}
            cy={toY(shownPoint.y)}
            r={5}
            fill="none"
            stroke="var(--accent)"
            strokeWidth={2}
          />
        )}
      </svg>
      <p className="muted small">
        Click a point to see its structure; the path is the bold line.
        {drawn.some((scan) => group && scan.energy_group !== group) &&
          ' Dashed: another level of theory, against its own lowest point.'}
        {other === 1 && ' 1 scan drives another coordinate and is not drawn.'}
        {other > 1 && ` ${other} scans drive another coordinate and are not drawn.`}
      </p>
    </div>
  )
}

/** The two axes with their end values, the coordinate's name and the energy unit. */
function ChartAxes({ scale, first, unit }: { scale: ChartScale; first: EditorScan | undefined; unit: string }) {
  const { width, height, left, right, top, bottom } = CHART
  const { xMin, xMax, yMin, yMax } = scale
  const scanUnit = first?.unit ?? ''
  const middle = (top + height - bottom) / 2
  return (
    <>
      <line x1={left} x2={width - right} y1={height - bottom} y2={height - bottom} stroke="var(--border)" />
      <line x1={left} x2={left} y1={top} y2={height - bottom} stroke="var(--border)" />
      <text x={left} y={height - 8} fontSize={10} fill="currentColor">
        {formatCoordinate(xMin, scanUnit)}
      </text>
      <text x={width - right} y={height - 8} fontSize={10} textAnchor="end" fill="currentColor">
        {formatCoordinate(xMax, scanUnit)} {scanUnit}
      </text>
      <text x={(left + width) / 2} y={height - 8} fontSize={10} textAnchor="middle" fill="currentColor">
        {first?.coordinate}
      </text>
      <text x={left - 4} y={top + 8} fontSize={10} textAnchor="end" fill="currentColor">
        {yMax.toFixed(1)}
      </text>
      <text x={left - 4} y={height - bottom} fontSize={10} textAnchor="end" fill="currentColor">
        {yMin.toFixed(1)}
      </text>
      <text x={10} y={middle} fontSize={10} textAnchor="middle" fill="currentColor" transform={`rotate(-90 10 ${middle})`}>
        ΔE ({unit})
      </text>
    </>
  )
}
