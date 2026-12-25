import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, type ClaudeAutonomy, type ClaudeStatus, type LaunchQuestion as Question } from '../api'
import { browserKey, openXterm, socketUrl, type Xterm } from '../terminal'
import type { BuildKind } from './BuildMechanism'
import { LaunchQuestion } from './LaunchQuestion'
import { Modal } from './Modal'
import { MoreMenu } from './MoreMenu'
import { errorText, limitText, sagaBudgetText, sagaWatchText } from '../util'

// D92: the Claude tab of the side panel (SidePanel.tsx), a terminal running the official
// Claude Code CLI on this computer (src/chembook3d/claude_panel.py). It stays mounted while
// hidden, so hiding it keeps the conversation running; the app remounts it for another
// investigation, which stops Claude Code.

type Phase =
  | { kind: 'idle' }
  | { kind: 'starting' }
  | { kind: 'running' }
  | { kind: 'ended'; message: string }

type Session = Xterm & {
  socket: WebSocket | null
  /** Claude Code ended or was stopped; a closing connection is then expected. */
  ended: boolean
}

/** D223: the warning shown before Claude may work on its own, with what it may start. With
 * `build` (D263a), for "Build mechanism from folder…": the job limit is the start dialog's, and
 * Claude works in a playground only, so an investigation offers no "Turn on here". */
// oxlint-disable-next-line complexity
export function AutonomyDialog({
  autonomy,
  playground,
  onCancel,
  onTurnOn,
  onPlaygroundFirst,
  build,
}: {
  autonomy: ClaudeAutonomy
  /** D235i: the open investigation is a playground. */
  playground: boolean
  onCancel: () => void
  onTurnOn: (jobLimit: number, cloud: boolean, sagaJobs: boolean) => void
  /** D235i: make a playground of this investigation and turn it on there instead. */
  onPlaygroundFirst?: (jobLimit: number, cloud: boolean, sagaJobs: boolean) => Promise<void>
  /** D263a: the build's own job limit, chosen in its start dialog. */
  build?: { jobLimit: number }
}) {
  const [limit, setLimit] = useState(build?.jobLimit ?? autonomy.job_limit)
  const [cloud, setCloud] = useState(false)
  // D272b: unticked each time; kept only while the switch stays on
  const [sagaJobs, setSagaJobs] = useState(false)
  const [making, setMaking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const first = !playground ? onPlaygroundFirst : undefined
  // What Claude will change: a playground, also when one is made first for a build.
  const copy = playground || (build !== undefined && first !== undefined)
  const makeFirst = () => {
    if (!first || making) return
    setMaking(true)
    setError(null)
    first(limit, cloud, sagaJobs).then(
      () => setMaking(false),
      (err: unknown) => {
        setMaking(false)
        setError(errorText(err))
      },
    )
  }
  return (
    <Modal
      title="Let Claude work on its own?"
      onClose={onCancel}
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          {first && (
            <button
              className="primary"
              disabled={making}
              title="A working copy of this investigation, opened with this switch on; this one is not changed"
              onClick={makeFirst}
            >
              {making ? 'Making…' : build ? 'Make a playground and start' : 'Make a playground first'}
            </button>
          )}
          {!(build && first) && (
            <button className="danger" disabled={making} onClick={() => onTurnOn(limit, cloud, sagaJobs)}>
              {build ? 'Turn on and start' : first ? 'Turn on here' : 'Turn on'}
            </button>
          )}
        </>
      }
    >
      <p>
        While this is on, Claude changes this {copy ? 'playground' : 'investigation'} without asking you first. It creates and changes nodes,
        edges, steps, branches, groups and analyses, imports files, and starts calculations on this computer. It also
        makes choices the app otherwise leaves to you, such as which pathway to follow or which conformer represents a
        group, and notes each one as “Claude chose”. It also opens pages on trusted literature sites (journals,
        preprints, reference data and program manuals) without asking, and a page can mislead it. Other sites still
        ask you.
      </p>
      {copy ? (
        <p>
          <strong>Claude can be wrong.</strong> Check its work before you rely on it: every change is marked “claude” in
          the history. Its original is not changed, so no backup is made; discard the playground if you do not want
          what Claude did.
        </p>
      ) : (
        <p>
          <strong>Claude can be wrong.</strong> Check its work before you rely on it: every change is marked “claude” in
          the history, and a copy of the investigation is saved now, in its backups folder.
        </p>
      )}
      {build && first && (
        <p>
          <strong>Claude builds in a playground:</strong> a working copy of this investigation, made now and opened
          with this switch on, while this one stays as it is.
        </p>
      )}
      {first && !build && (
        <p>
          <strong>Or make a playground first:</strong> a working copy of this investigation, opened with this switch
          on, for Claude to work in while this one stays as it is. Start Claude there once it opens.
        </p>
      )}
      <p className="muted">
        Still asked or switched off: deleting anything Claude did not make itself, everything on a server beyond new
        files where you allowed them, and shell and file tools. It turns off when the app restarts.
      </p>
      {build ? (
        <p>Longest local job Claude may start: {limitText(limit)}.</p>
      ) : (
        <label>
          Longest local job Claude may start{' '}
          <select value={limit} onChange={(event) => setLimit(Number(event.target.value))}>
            {autonomy.job_limits.map((seconds) => (
              <option key={seconds} value={seconds}>
                {limitText(seconds)}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="check">
        <input type="checkbox" checked={cloud} onChange={(event) => setCloud(event.target.checked)} /> Also start
        cloud sessions (uses your Claude usage)
      </label>
      {!build && (
        <label className="check">
          <input type="checkbox" checked={sagaJobs} onChange={(event) => setSagaJobs(event.target.checked)} /> Also
          submit Saga node jobs without asking, within the standing budget set on Saga (each one is listed here
          with a Stop)
        </label>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

/** How often the panel looks for a cloud job's launch that waits for an answer (ms). */
const QUESTION_POLL = 2500
/** D263a: a request is typed once Claude Code's screen has been still this long (ms), so it
 * lands in its prompt rather than in its start-up; Enter follows a moment later, so the line is
 * not taken for a paste. */
const TYPE_AFTER_QUIET = 800
const ENTER_AFTER = 150

/** D263a, D343: what "Build mechanism from …" hands the panel: the line to type and how Claude
 * is to work on its own for it. */
export type BuildRun = { text: string; jobLimit: number; cloud: boolean }

// oxlint-disable-next-line complexity
export function ClaudePanel({
  open,
  onAttention,
  playground = false,
  onPlaygroundFirst,
  build = null,
  onBuildTaken,
  onBuildMechanism,
}: {
  /** The panel is shown on this tab. */
  open: boolean
  /** A cloud job's launch asks something: show the panel. */
  onAttention: () => void
  /** D235i: the open investigation is a playground. */
  playground?: boolean
  /** D235i: "Make a playground first" on the Work on its own warning. */
  onPlaygroundFirst?: (jobLimit: number, cloud: boolean) => Promise<void>
  /** D263a: a build to start here: Work on its own at its limit, then a new conversation with
   * its line typed in, where the person sees it and can stop it. */
  build?: BuildRun | null
  /** The build was taken, so it starts once. */
  onBuildTaken?: () => void
  /** D263a, D343: "Build mechanism from …" in the panel's menu. */
  onBuildMechanism?: (from: BuildKind) => void
}) {
  const [status, setStatus] = useState<ClaudeStatus | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' })
  const host = useRef<HTMLDivElement>(null)
  const session = useRef<Session | null>(null)
  const [question, setQuestion] = useState<Question | null>(null)
  const [autonomy, setAutonomy] = useState<ClaudeAutonomy | null>(null)
  const [asking, setAsking] = useState(false)
  const attention = useRef(onAttention)
  useEffect(() => {
    attention.current = onAttention
  }, [onAttention])

  // D93: a `claude --cloud` launch that stops at a question is answered here, never in
  // another terminal.
  useEffect(() => {
    if (question !== null || !status?.enabled) return
    let stopped = false
    const look = () =>
      api.claudeLaunches().then(
        (waiting) => {
          if (stopped || waiting.length === 0) return
          setQuestion(waiting[0])
          attention.current()
        },
        () => undefined,
      )
    void look()
    const timer = window.setInterval(() => void look(), QUESTION_POLL)
    return () => {
      stopped = true
      window.clearInterval(timer)
    }
  }, [question, status?.enabled])

  const load = () =>
    api.claudeStatus().then(
      (next) => {
        setStatusError(null)
        setStatus(next)
      },
      (err: unknown) => setStatusError(errorText(err)),
    )

  useEffect(() => {
    if (status === null) void load()
  }, [status])

  // D223: whether Claude works on its own here; read again when the panel is shown, since
  // another tab may have changed it.
  const usable = status?.enabled === true && status.available && status.notebook_tools
  useEffect(() => {
    if (!usable || !open) return
    let stopped = false
    api.claudeAutonomy().then(
      (next) => {
        if (!stopped) setAutonomy(next)
      },
      () => undefined,
    )
    return () => {
      stopped = true
    }
  }, [usable, open])

  // D272g: while it is on, read it again every minute for the Saga jobs the app follows.
  const alone = autonomy?.on === true
  useEffect(() => {
    if (!usable || !open || !alone) return
    let stopped = false
    const timer = window.setInterval(() => {
      api.claudeAutonomy().then(
        (next) => {
          if (!stopped) setAutonomy(next)
        },
        () => undefined,
      )
    }, 60_000)
    return () => {
      stopped = true
      window.clearInterval(timer)
    }
  }, [usable, open, alone])
  const saga = sagaWatchText(autonomy?.on ? autonomy.saga : null)
  // D272b: the jobs Claude submitted without the dialog, each with the person's Stop
  const unattended = (autonomy?.on && autonomy.saga?.unattended) || []
  const budget = autonomy?.saga_jobs ? sagaBudgetText(autonomy.saga?.budget) : null
  const [stopping, setStopping] = useState<string | null>(null)
  const [stopError, setStopError] = useState<string | null>(null)
  const stopSaga = async (serverId: string, attempt: string) => {
    setStopping(attempt)
    setStopError(null)
    try {
      await api.stopSagaJob(serverId, attempt)
      setAutonomy(await api.claudeAutonomy())
    } catch (err) {
      setStopError(errorText(err))
    } finally {
      setStopping(null)
    }
  }

  // Stop Claude Code when the panel goes away (another investigation, or closing it).
  useEffect(
    () => () => {
      const current = session.current
      session.current = null
      current?.socket?.close()
      current?.dispose()
    },
    [],
  )

  // Fit the terminal when the panel is shown again.
  useEffect(() => {
    const current = session.current
    if (!open || !current) return
    current.fit.fit()
    current.term.focus()
  }, [open])

  // D263a: the build this panel took, and how it tells the app the build is done with: once
  // its line is typed, or its Claude Code ended first. A panel that goes away before then (the
  // app remounts it for the playground) leaves the build for the panel that replaces it.
  const takenBuild = useRef<BuildRun | null>(null)
  const buildTaken = useRef(onBuildTaken)
  useEffect(() => {
    buildTaken.current = onBuildTaken
  }, [onBuildTaken])

  const start = async (resume: boolean, typed?: string) => {
    const handedOver = () => {
      if (typed !== undefined) buildTaken.current?.()
    }
    setPhase({ kind: 'starting' })
    const previous = session.current
    session.current = null
    previous?.socket?.close()
    previous?.dispose()
    try {
      const { token } = await api.claudeSession(resume)
      const element = host.current
      if (!element) return
      const xterm = await openXterm(element)
      const { term } = xterm
      const current: Session = { ...xterm, socket: null, ended: false }
      session.current = current

      const socket = new WebSocket(
        socketUrl('/api/claude/terminal', { token, rows: String(term.rows), cols: String(term.cols) }),
      )
      current.socket = socket
      const send = (message: object) => {
        if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
      }
      // D263a: the line to type once Claude Code is ready for it.
      let pending = typed ?? null
      let quiet: number | undefined
      const typeWhenQuiet = () => {
        window.clearTimeout(quiet)
        quiet = window.setTimeout(() => {
          if (pending === null || session.current !== current) return
          send({ type: 'input', data: pending })
          pending = null
          handedOver()
          window.setTimeout(() => send({ type: 'input', data: '\r' }), ENTER_AFTER)
        }, TYPE_AFTER_QUIET)
      }
      let tooOld = false
      socket.onopen = () => {
        setPhase({ kind: 'running' })
        term.focus()
      }
      socket.onmessage = (event) => {
        const message = JSON.parse(String(event.data)) as
          | { type: 'output'; data: string }
          | { type: 'exit'; code: number | null }
        if (message.type === 'output') {
          term.write(message.data)
          // D312a: an older Claude Code ends at once with "error: unknown option '--tools'" and the like
          if (/unknown option/i.test(message.data)) tooOld = true
          if (pending !== null) typeWhenQuiet()
        } else {
          window.clearTimeout(quiet)
          current.ended = true
          handedOver()
          if (session.current === current)
            setPhase({
              kind: 'ended',
              message: tooOld
                ? 'Claude Code has ended. This version is too old for the panel: update Claude Code, then start again.'
                : 'Claude Code has ended.',
            })
        }
      }
      socket.onclose = (event) => {
        if (current.ended || session.current !== current) return
        handedOver()
        setPhase({
          kind: 'ended',
          message:
            event.code === 1008
              ? 'The app refused the connection. Start Claude again from this window.'
              : event.code === 1013
                ? 'Too many Claude panels are open. Close one in another tab, then start again.'
                : 'The connection to Claude Code was lost.',
        })
      }
      term.onData((data) => send({ type: 'input', data }))
      term.onResize(({ rows, cols }) => send({ type: 'resize', rows, cols }))
      term.attachCustomKeyEventHandler((event) => {
        if (browserKey(event, term)) return false
        // Shift+Enter starts a new line in Claude Code's prompt (as its /terminal-setup does).
        if (event.key === 'Enter' && event.shiftKey && !event.ctrlKey && !event.altKey) {
          if (event.type === 'keydown') send({ type: 'input', data: '\x1b\r' })
          return false
        }
        return true
      })
    } catch (err) {
      handedOver()
      setPhase({ kind: 'ended', message: errorText(err) })
      setStatus(null)
    }
  }

  const stop = () => {
    const current = session.current
    if (!current) return
    current.ended = true
    current.socket?.close()
    setPhase({ kind: 'ended', message: 'Claude Code was stopped.' })
  }

  // D223: the app stops every Claude terminal when the switch changes, because a session's
  // permissions are written when it starts. Turning it on starts Claude again in the same
  // conversation; turning it off leaves it stopped, which is what Stop is for.
  const switchAutonomy = async (on: boolean, jobLimit?: number, cloud?: boolean, sagaJobs?: boolean) => {
    const current = session.current
    const wasRunning = phase.kind === 'running' || phase.kind === 'starting'
    if (current) current.ended = true
    setAsking(false)
    try {
      setAutonomy(await api.setClaudeAutonomy({ on, job_limit: jobLimit, cloud, saga_jobs: sagaJobs }))
    } catch (err) {
      if (current) current.ended = false
      setPhase({ kind: 'ended', message: errorText(err) })
      return
    }
    if (!wasRunning) return
    current?.socket?.close()
    if (on) void start(true)
    else setPhase({ kind: 'ended', message: 'Claude was stopped. It asks before each change again.' })
  }

  // D263a: a build starts once: Work on its own at the build's limit (the person accepted its
  // warning in the start dialog, or had it on already), then a new conversation with the
  // build's line typed in.
  useEffect(() => {
    if (!build || !usable || autonomy === null || takenBuild.current === build) return
    takenBuild.current = build
    const run = async () => {
      if (!autonomy.on || autonomy.job_limit !== build.jobLimit) {
        const current = session.current
        if (current) current.ended = true
        try {
          setAutonomy(
            await api.setClaudeAutonomy({
              on: true,
              job_limit: build.jobLimit,
              cloud: autonomy.on ? autonomy.cloud : build.cloud,
            }),
          )
        } catch (err) {
          if (current) current.ended = false
          buildTaken.current?.()
          setPhase({ kind: 'ended', message: errorText(err) })
          return
        }
      }
      await start(false, build.text)
    }
    void run()
    // `start` is this render's; it reads only refs and setters.
  }, [build, usable, autonomy])

  // A picture on the clipboard pastes no text; Claude Code reads it from the clipboard
  // itself when it gets Ctrl+V.
  const onPaste = (event: React.ClipboardEvent) => {
    const current = session.current
    if (!current || event.clipboardData.getData('text')) return
    if (current.socket?.readyState === WebSocket.OPEN) {
      current.socket.send(JSON.stringify({ type: 'input', data: '\x16' }))
    }
  }

  const running = phase.kind === 'running' || phase.kind === 'starting'
  const startButtons = (
    <div className="buttons">
      <button className="primary" onClick={() => void start(false)}>
        New conversation
      </button>
      <button onClick={() => void start(true)} title="claude --continue: the last conversation for this investigation">
        Continue last conversation
      </button>
    </div>
  )

  return (
    <section className="side-pane" hidden={!open}>
      <div className="claude-head">
        <strong>Claude</strong>
        <span className="muted small">
          {phase.kind === 'running' ? 'Claude Code is running' : phase.kind === 'starting' ? 'Starting…' : ''}
        </span>
        <span className="spacer" />
        {usable && onBuildMechanism && (
          <MoreMenu
            label="More for Claude"
            items={[
              {
                label: 'Build mechanism from folder…',
                icon: 'folder',
                title: 'Claude builds the mechanism from a folder of outputs, in a playground, working on its own (D263)',
                onSelect: () => onBuildMechanism('folder'),
              },
              {
                label: 'Build mechanism from a paper…',
                icon: 'book',
                title: 'Claude builds the mechanism of a paper and records the energies it reports, in a playground (D343)',
                onSelect: () => onBuildMechanism('paper'),
              },
            ]}
          />
        )}
        {usable && autonomy && (
          <label
            className="check"
            title="Claude then changes this investigation without asking first. A warning says what that means before it is turned on."
          >
            <input
              type="checkbox"
              checked={autonomy.on}
              onChange={(event) => (event.target.checked ? setAsking(true) : void switchAutonomy(false))}
            />{' '}
            Work on its own
          </label>
        )}
        {running && <button onClick={stop}>Stop</button>}
      </div>
      {autonomy?.on && (
        <div className="claude-alone" role="status" aria-label="Working on its own">
          <span>
            <strong>Claude is working on its own.</strong> It changes this {playground ? 'playground' : 'investigation'}{' '}
            without asking, and starts local jobs of up to {limitText(autonomy.job_limit)}
            {autonomy.cloud ? ' and cloud sessions' : ''}
            {autonomy.saga_jobs ? ', and submits Saga node jobs within the standing budget' : ''}. Jobs it started
            keep running when you stop it; cancel them in Local jobs.{saga && ` ${saga}`}
            {budget && ` ${budget}`}
          </span>
          <button onClick={() => void switchAutonomy(false)}>Stop and turn off</button>
        </div>
      )}
      {autonomy?.rule_notice && (
        <p className="claude-rule-notice" role="status">
          {autonomy.rule_notice}
        </p>
      )}
      {autonomy?.on && unattended.length > 0 && (
        <ul className="claude-unattended" aria-label="Saga jobs submitted without asking">
          {unattended.map((job) => (
            <li key={job.attempt}>
              <span>
                {job.name}, Slurm job {job.job_id}
                {job.stopped ? ' (stopped)' : ''}
              </span>
              <button
                disabled={Boolean(job.stopped) || stopping === job.attempt}
                title="Cancel this job on Saga (scancel). A stopped job is not retried."
                onClick={() => void stopSaga(job.server_id, job.attempt)}
              >
                {stopping === job.attempt ? 'Stopping…' : 'Stop'}
              </button>
            </li>
          ))}
          {stopError && <li role="alert">{stopError}</li>}
        </ul>
      )}
      {asking &&
        autonomy &&
        // On the page, not in the panel, whose text is the terminal's.
        createPortal(
          <AutonomyDialog
            autonomy={autonomy}
            playground={playground}
            onCancel={() => setAsking(false)}
            onTurnOn={(jobLimit, cloud, sagaJobs) => void switchAutonomy(true, jobLimit, cloud, sagaJobs)}
            onPlaygroundFirst={onPlaygroundFirst}
          />,
          document.body,
        )}
      {question && <LaunchQuestion key={question.job_id} question={question} onDone={() => setQuestion(null)} />}
      {phase.kind === 'idle' && (
        <div className="claude-intro">
          {statusError ? (
            <p role="alert" className="error">
              {statusError}
            </p>
          ) : status === null ? (
            <p className="muted">Looking for Claude Code…</p>
          ) : !status.enabled ? (
            <p role="alert" className="error">
              {status.reason}
            </p>
          ) : !status.available ? (
            <>
              <p>
                Claude Code is not installed on this computer. Install it, run <code>claude</code> once in a
                terminal to sign in with your Claude account, then check again.
              </p>
              <pre className="claude-command">{status.install.command}</pre>
              <p>
                <a href={status.install.docs} target="_blank" rel="noreferrer">
                  Installation guide
                </a>
              </p>
              <div className="buttons">
                <button onClick={() => void load()}>Check again</button>
              </div>
            </>
          ) : (
            <>
              <p>
                Claude Code runs here with your own Claude sign-in. It works on the investigation open in this
                window, {autonomy?.on ? 'changes it without asking while it works on its own' : 'asks before it changes anything'},
                and cannot use a shell or edit files. It can search the web for the literature.
              </p>
              {!status.notebook_tools && (
                <p className="muted">
                  This version of Chembook3D has no notebook tools for Claude yet, so it can only answer from what you
                  tell it.
                </p>
              )}
              <p className="muted small">
                If Claude Code asks you to sign in or to trust this folder, follow its steps in the panel. Shift+Enter
                starts a new line; Ctrl+C with text selected copies it.
              </p>
              {startButtons}
            </>
          )}
        </div>
      )}
      <div
        className="claude-terminal"
        ref={host}
        hidden={phase.kind === 'idle'}
        onPasteCapture={onPaste}
        data-testid="claude-terminal"
      />
      {phase.kind === 'ended' && (
        <div className="claude-ended" role="status">
          <span>{phase.message}</span>
          {startButtons}
        </div>
      )}
    </section>
  )
}
