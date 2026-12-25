import { useEffect, useState, type ReactNode } from 'react'
import { api, type ClaudeAutonomy, type ClaudeStatus } from '../api'
import { buildMechanismCommand, buildPaperCommand, errorText, limitText } from '../util'
import { AutonomyDialog, type BuildRun } from './ClaudePanel'
import { FolderPicker } from './FolderPicker'
import { FileBrowser } from './ImportDialog'
import { Modal } from './Modal'

/** What a build starts from: a folder of outputs (D263) or a paper (D343). */
export type BuildKind = 'folder' | 'paper'

/** D263f: the longest local job Claude may start for a build, changeable in the start dialog. */
export const BUILD_JOB_LIMIT = 4 * 3600
/** D263f, D265d, A185: the same while filling gaps with MACE guesses (TS guesses take longer). */
export const GAPS_JOB_LIMIT = 6 * 3600

type DialogProps = {
  /** The open investigation is a playground already. */
  playground: boolean
  onCancel: () => void
  /** For an investigation, resolves once the playground is open (a refusal shows here). */
  onStart: (build: BuildRun) => Promise<void> | void
}

/** The start dialog of the build asked for. */
export function BuildDialog({ kind, ...props }: DialogProps & { kind: BuildKind }) {
  return kind === 'paper' ? <PaperDialog {...props} /> : <FolderDialog {...props} />
}

/** What both start dialogs read first: Claude Code, Work on its own, the last folder used. */
function useBuildSetup() {
  const [status, setStatus] = useState<ClaudeStatus | null>(null)
  const [autonomy, setAutonomy] = useState<ClaudeAutonomy | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [lastFolder, setLastFolder] = useState<string | undefined>(undefined)

  useEffect(() => {
    api.claudeStatus().then(setStatus, (err: unknown) => setError(errorText(err)))
    api.claudeAutonomy().then(setAutonomy, (err: unknown) => setError(errorText(err)))
    api.settings().then(
      (settings) => setLastFolder(settings.last_import_folder || undefined),
      () => undefined,
    )
  }, [])

  const usable = status !== null && status.enabled && status.available && status.notebook_tools
  return { status, autonomy, error, lastFolder, usable }
}

/** Why Claude cannot build here, or null. */
function unusableReason(status: ClaudeStatus | null): string | null {
  if (status === null || (status.enabled && status.available && status.notebook_tools)) return null
  if (status.reason) return status.reason
  return status.available
    ? 'This version of Chembook3D has no notebook tools for Claude.'
    : 'Claude Code is not installed on this computer; the Claude panel says how to install it.'
}

/** The frame of a start dialog: what it asks (`children`), the job limit, the line Claude is
 * started with, and on Start the Work on its own warning (D223), unless the switch is on here
 * already. Accepting it hands the build to `onStart`, which makes a playground of an
 * investigation first (Claude never makes one). */
function StartFrame({
  title,
  setup,
  command,
  complete,
  limit,
  onLimit,
  playground,
  onCancel,
  onStart,
  options,
  children,
}: DialogProps & {
  title: string
  setup: ReturnType<typeof useBuildSetup>
  /** The line typed into the panel. */
  command: string
  /** Everything the build needs has been given. */
  complete: boolean
  limit: number
  onLimit: (seconds: number) => void
  /** What is asked below the job limit. */
  options?: ReactNode
  children: ReactNode
}) {
  const [warning, setWarning] = useState(false)
  const { autonomy, usable } = setup
  const limits = [...new Set([...(autonomy?.job_limits ?? []), BUILD_JOB_LIMIT, GAPS_JOB_LIMIT])].sort((a, b) => a - b)
  const reason = unusableReason(setup.status)

  if (warning && autonomy)
    return (
      <AutonomyDialog
        autonomy={autonomy}
        playground={playground}
        build={{ jobLimit: limit }}
        onCancel={() => setWarning(false)}
        onTurnOn={(jobLimit, cloud) => void onStart({ text: command, jobLimit, cloud })}
        onPlaygroundFirst={async (jobLimit, cloud) => {
          await onStart({ text: command, jobLimit, cloud })
        }}
      />
    )

  const start = () => {
    if (!complete || !usable || autonomy === null) return
    // On already in this playground: its warning was accepted; the build's limit applies.
    if (playground && autonomy.on) void onStart({ text: command, jobLimit: limit, cloud: autonomy.cloud })
    else setWarning(true)
  }

  return (
    <Modal
      title={title}
      onClose={onCancel}
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={!complete || !usable || autonomy === null} onClick={start}>
            Start…
          </button>
        </>
      }
    >
      {children}
      <label>
        Longest local job Claude may start{' '}
        <select value={limit} onChange={(event) => onLimit(Number(event.target.value))}>
          {limits.map((seconds) => (
            <option key={seconds} value={seconds}>
              {limitText(seconds)}
            </option>
          ))}
        </select>
      </label>
      {options}
      {complete && (
        <p className="muted small build-command">
          Claude is started in its panel with <code>{command}</code>, where you can follow it and stop it.
        </p>
      )}
      {reason && <p role="alert">{reason}</p>}
      {setup.error && <p role="alert">{setup.error}</p>}
    </Modal>
  )
}

/** Where Claude builds, as the dialogs say it. */
function buildPlace(playground: boolean): string {
  return playground ? 'this playground' : 'a playground of this investigation'
}

/** D263a, FR-PANEL-09: "Build mechanism from folder…": the folder of outputs, the literature
 * tick box (D263h) and the gaps tick box (D265d; ticked, the job limit defaults to 6 h, else
 * 4 h, until the person picks one). */
function FolderDialog(props: DialogProps) {
  const setup = useBuildSetup()
  const [folder, setFolder] = useState('')
  const [chosenLimit, setChosenLimit] = useState<number | null>(null)
  const [literature, setLiterature] = useState(true)
  const [gaps, setGaps] = useState(true)
  const [browsing, setBrowsing] = useState(false)
  const chosen = folder.trim()

  if (browsing)
    return (
      <FolderPicker
        mode="folder"
        title="Folder of outputs"
        initialPath={chosen || setup.lastFolder}
        onCancel={() => setBrowsing(false)}
        onChoose={(path) => {
          setFolder(path)
          setBrowsing(false)
        }}
      />
    )

  return (
    <StartFrame
      {...props}
      title="Build mechanism from folder"
      setup={setup}
      command={buildMechanismCommand(chosen, literature, gaps)}
      complete={chosen !== ''}
      limit={chosenLimit ?? (gaps ? GAPS_JOB_LIMIT : BUILD_JOB_LIMIT)}
      onLimit={setChosenLimit}
      options={
        <>
          <label className="check">
            <input type="checkbox" checked={literature} onChange={(event) => setLiterature(event.target.checked)} />{' '}
            Use the literature where it helps
          </label>
          <label className="check">
            <input type="checkbox" checked={gaps} onChange={(event) => setGaps(event.target.checked)} /> Fill gaps with
            MACE guesses
          </label>
          {gaps && (
            <p className="muted small">
              Up to 10 missing minima, transition states or free species are built with MACE-OMOL-0 between the
              structures the folder has, as planned nodes marked “MACE guess” with low-confidence edges.
            </p>
          )}
        </>
      }
    >
      <p>
        Claude reads every output in the folder, imports it into {buildPlace(props.playground)} and links the structures
        into a mechanism, working on its own. Each edge it proposes carries its evidence and waits for your review; what
        it cannot settle it flags in a summary note.
      </p>
      <div className="path-row">
        <input
          aria-label="Folder of outputs"
          placeholder="The folder with the outputs"
          value={folder}
          onChange={(event) => setFolder(event.target.value)}
        />
        <button onClick={() => setBrowsing(true)}>Browse…</button>
      </div>
    </StartFrame>
  )
}

const isPdf = (name: string) => /\.pdf$/i.test(name)
const isSupporting = (name: string) => /\.(pdf|xyz|txt)$/i.test(name)
const parentFolder = (path: string) => path.replace(/[\\/][^\\/]*$/, '')

/** FR-PANEL-17, D343: "Build mechanism from a paper…": the paper, any supporting files and
 * which part of it to build. */
function PaperDialog(props: DialogProps) {
  const setup = useBuildSetup()
  const [paper, setPaper] = useState('')
  const [supporting, setSupporting] = useState<string[]>([])
  const [part, setPart] = useState('')
  const [limit, setLimit] = useState(BUILD_JOB_LIMIT)
  const [picking, setPicking] = useState<'paper' | 'supporting' | null>(null)
  const chosen = paper.trim()

  if (picking) {
    const pick = (path: string) => {
      if (picking === 'paper') setPaper(path)
      else setSupporting((files) => (files.includes(path) ? files : [...files, path]))
      setPicking(null)
    }
    return (
      <Modal
        title={picking === 'paper' ? 'Choose the paper' : 'Add supporting information'}
        onClose={() => setPicking(null)}
        actions={<button onClick={() => setPicking(null)}>Cancel</button>}
      >
        <FileBrowser
          onPick={pick}
          initialPath={chosen ? parentFolder(chosen) : undefined}
          accept={picking === 'paper' ? isPdf : isSupporting}
        />
      </Modal>
    )
  }

  return (
    <StartFrame
      {...props}
      title="Build mechanism from a paper"
      setup={setup}
      command={buildPaperCommand([chosen, ...supporting], part)}
      complete={isPdf(chosen)}
      limit={limit}
      onLimit={setLimit}
    >
      <p>
        Claude reads the paper, makes its structures and steps in {buildPlace(props.playground)} and records the energies
        it reports, working on its own. The files are read from this computer; nothing is downloaded.
      </p>
      <div className="field">
        <span>Paper (PDF)</span>
        <div className="path-row">
          <input
            aria-label="Paper"
            placeholder="The paper's PDF"
            value={paper}
            onChange={(event) => setPaper(event.target.value)}
          />
          <button onClick={() => setPicking('paper')}>Browse…</button>
        </div>
      </div>
      <div className="field">
        <span>Supporting information (PDF, XYZ or text)</span>
        {supporting.length > 0 && (
          <ul className="plain chosen-files" aria-label="Supporting files">
            {supporting.map((path) => (
              <li key={path}>
                <span title={path}>{path}</span>
                <button
                  className="small quiet"
                  aria-label={`Remove ${path}`}
                  onClick={() => setSupporting((files) => files.filter((file) => file !== path))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <div>
          <button className="small" onClick={() => setPicking('supporting')}>
            Add a file…
          </button>
        </div>
      </div>
      <label className="field">
        <span>Which part (optional)</span>
        <input
          value={part}
          placeholder="e.g. the cycle of catalyst 2a, Figure 4"
          onChange={(event) => setPart(event.target.value)}
        />
      </label>
    </StartFrame>
  )
}
