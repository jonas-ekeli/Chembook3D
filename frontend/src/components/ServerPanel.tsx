import { useEffect, useRef, useState } from 'react'
import { api, serverFields as fields, type LoginStep, type RemoteServer, type ServerFields } from '../api'
import { browserKey, openXterm, socketUrl, type Xterm } from '../terminal'
import { errorText } from '../util'
import { SagaJobs } from './SagaJobs'
import { StandingRules } from './StandingRules'

// D122: a server's tab in the side panel (SidePanel.tsx). Logged out, it shows the server's
// details and "Log in", which shows the server's own prompts (password, then the one-time
// code) and an unknown host key to trust. Logged in, it is a terminal on the shell the keeper
// holds, so closing the app and starting it again shows the same shell. With X11 ticked (D123a)
// the shell forwards X11 windows (Molden) to an X server on this computer such as Xming.
// "Let Claude add new files on this server" (D126, worded generally in D298 and D301) is the user's
// go-ahead for Claude's `write_server_file`, off at every login; the files Claude wrote are
// listed below it. Where it may write is the keeper's rule, so the tooltip says it for both cases.

type Shell = Xterm & {
  socket: WebSocket | null
  /** The shell or the connection ended, or the pane closed it; a closing socket is expected. */
  ended: boolean
}

/** D298, D301: what the write go-ahead allows, the same words for every server. */
const WRITES_HINT =
  'Claude writes the text and the app saves it as a new file over your SSH login. ' +
  'On Saga with a work folder: only new .xyz geometries in its geometries folder, which every Saga ' +
  'node job Claude prepares needs (submitting is a separate choice). On other servers: new files in ' +
  "the terminal's current folder and below. Claude never replaces, edits, deletes or runs anything " +
  'there. Off again at every login.'

function since(seconds: number | null): string {
  if (seconds === null) return ''
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

// oxlint-disable-next-line complexity
export function ServerPanel({
  server,
  servers,
  open,
  onChanged,
  onImportHere,
  onInspect,
  onScans,
  onArchive,
  onArchiveReport,
  onCwd,
}: {
  server: RemoteServer
  /** All saved servers, to save this one's changes among them. */
  servers: RemoteServer[]
  /** The panel is shown on this tab. */
  open: boolean
  /** Reload the servers and their connections. */
  onChanged: () => Promise<void> | void
  /** List the files in the shell's current directory to import some (D122e). */
  onImportHere: () => void
  /** D123c: `inspect FILE` was typed in the terminal: open the files it named in the Inspect
   * window, as one list (D129). */
  onInspect: (paths: string[]) => void
  /** D138: `scans FILE` was typed: open the files it named in the scan editor. */
  onScans: (paths: string[]) => void
  /** D315: "Archive…" on the tab. */
  onArchive: () => void
  /** D315b: the archive script ended in the terminal and named its report file. */
  onArchiveReport: (paths: string[]) => void
  /** The terminal's directory changed, for the rest of the app (Send to, D122f). */
  onCwd: (path: string | null) => void
}) {
  const [edit, setEdit] = useState<ServerFields>(fields(server))
  const [error, setError] = useState<string | null>(null)
  const [step, setStep] = useState<LoginStep | null>(null)
  const [answers, setAnswers] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [cwd, setCwd] = useState<string | null>(server.cwd)
  const [ended, setEnded] = useState<string | null>(null)
  const host = useRef<HTMLDivElement>(null)
  const shell = useRef<Shell | null>(null)
  const firstInput = useRef<HTMLInputElement>(null)

  // Follow the saved details and the reported directory when they change (React's pattern for
  // state reset from props, done while rendering).
  const saved = JSON.stringify(fields(server))
  const [seen, setSeen] = useState({ saved, cwd: server.cwd })
  if (seen.saved !== saved || seen.cwd !== server.cwd) {
    setSeen({ saved, cwd: server.cwd })
    if (seen.saved !== saved) setEdit(fields(server))
    if (seen.cwd !== server.cwd) setCwd(server.cwd)
  }

  const changed =
    edit.name !== server.name ||
    edit.host !== server.host ||
    edit.port !== server.port ||
    edit.username !== server.username ||
    edit.x11 !== server.x11 ||
    edit.x11_display !== server.x11_display

  const detach = () => {
    const current = shell.current
    shell.current = null
    if (current) {
      current.ended = true
      current.socket?.close()
      current.dispose()
    }
  }
  useEffect(() => detach, [])

  // Attach the terminal to the keeper's shell once the tab is shown while logged in.
  const attach = async () => {
    detach()
    setEnded(null)
    const element = host.current
    if (!element) return
    const xterm = await openXterm(element)
    const { term } = xterm
    const current: Shell = { ...xterm, socket: null, ended: false }
    shell.current = current
    try {
      const { token } = await api.remoteTerminal(server.id)
      if (shell.current !== current) return
      const socket = new WebSocket(
        socketUrl('/api/remote/terminal', { token, rows: String(term.rows), cols: String(term.cols) }),
      )
      current.socket = socket
      const send = (message: object) => {
        if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
      }
      socket.onopen = () => term.focus()
      socket.onmessage = (event) => {
        const message = JSON.parse(String(event.data)) as
          | { type: 'output'; data: string }
          | { type: 'hello'; cwd: string | null }
          | { type: 'cwd'; path: string }
          | { type: 'inspect'; paths?: string[]; path?: string }
          | { type: 'scans'; paths: string[] }
          | { type: 'archive_report'; paths: string[] }
          | { type: 'written'; path: string }
          | { type: 'exit'; message: string }
        if (message.type === 'output') term.write(message.data)
        // D129: a keeper from before sends one file at a time
        else if (message.type === 'inspect') onInspect(message.paths ?? (message.path ? [message.path] : []))
        else if (message.type === 'scans') onScans(message.paths)
        else if (message.type === 'archive_report') onArchiveReport(message.paths)
        else if (message.type === 'written') void onChanged()
        else if (message.type === 'hello' || message.type === 'cwd') {
          const path = message.type === 'hello' ? message.cwd : message.path
          setCwd(path)
          onCwd(path)
        }
        else {
          current.ended = true
          if (shell.current === current) setEnded(message.message)
          void onChanged()
        }
      }
      socket.onclose = (event) => {
        if (current.ended || shell.current !== current) return
        setEnded(
          event.code === 1008
            ? 'The app refused the connection to the terminal.'
            : 'The terminal lost its connection to the app.',
        )
      }
      term.onData((data) => send({ type: 'input', data }))
      term.onResize(({ rows, cols }) => send({ type: 'resize', rows, cols }))
      term.attachCustomKeyEventHandler((event) => !browserKey(event, term))
    } catch (err) {
      setEnded(errorText(err))
    }
  }

  // Attach when the tab is shown while logged in; let go when the connection has ended. A
  // shell that ended keeps its output on screen until a new one starts.
  useEffect(() => {
    if (!server.connected) {
      if (shell.current) detach()
      return
    }
    if (open && server.shell === 'running' && shell.current === null) void attach()
  }, [open, server.connected, server.shell]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const current = shell.current
    if (!open || !current) return
    current.fit.fit()
    current.term.focus()
  }, [open])

  useEffect(() => {
    if (step?.kind === 'prompts') firstInput.current?.focus()
  }, [step])

  const size = () => {
    const term = shell.current?.term
    return { rows: term?.rows ?? 30, cols: term?.cols ?? 100 }
  }

  const follow = async (next: Promise<LoginStep>) => {
    setBusy(true)
    setError(null)
    try {
      let result = await next
      while (result.kind === 'waiting' && result.login) result = await api.remoteNext(result.login)
      setAnswers([])
      if (result.kind === 'connected') {
        setStep(null)
        await onChanged()
      } else if (result.kind === 'failed') {
        setStep(null)
        setError(result.message)
      } else {
        setAnswers(result.kind === 'prompts' ? result.prompts.map(() => '') : [])
        setStep(result)
      }
    } catch (err) {
      setStep(null)
      setAnswers([])
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const logIn = () => {
    const { rows, cols } = size()
    void follow(api.remoteLogin(server.id, { username: edit.username.trim(), rows, cols }).then(async (first) => {
      await onChanged() // the user name is saved with the server
      return first
    }))
  }

  const cancel = async () => {
    const login = step?.login
    setStep(null)
    setAnswers([])
    if (login) await api.remoteCancel(login).catch(() => undefined)
  }

  const save = async () => {
    setError(null)
    try {
      await api.saveServers(servers.map((s) => (s.id === server.id ? edit : fields(s))))
      await onChanged()
    } catch (err) {
      setError(errorText(err))
    }
  }

  const remove = async () => {
    if (!window.confirm(`Remove ${server.name} from the list? Nothing on the server changes.`)) return
    try {
      await api.saveServers(servers.filter((s) => s.id !== server.id).map(fields))
      await onChanged()
    } catch (err) {
      setError(errorText(err))
    }
  }

  const logOut = async () => {
    detach()
    await api.remoteLogout(server.id).catch(() => undefined)
    setEnded(null)
    await onChanged()
  }

  const newShell = async (restart = false) => {
    if (restart && !window.confirm('Start a new shell? Whatever runs in the current one stops.')) return
    const { rows, cols } = size()
    try {
      await api.remoteShell(server.id, rows, cols, restart)
      await onChanged()
      await attach()
    } catch (err) {
      setEnded(errorText(err))
    }
  }

  const claudeWrites = async (allow: boolean) => {
    setError(null)
    try {
      await api.remoteClaudeWrites(server.id, allow)
      await onChanged()
    } catch (err) {
      setError(errorText(err))
    }
  }

  const account = `${server.username}@${server.host}${server.port === 22 ? '' : `:${server.port}`}`
  const x11Fields = (
    <>
      <label className="check">
        <input
          type="checkbox"
          checked={edit.x11 ?? false}
          onChange={(event) => setEdit({ ...edit, x11: event.target.checked })}
        />{' '}
        X11 windows
      </label>
      {edit.x11 && (
        <label className="check">
          on{' '}
          <input
            aria-label="X11 display"
            size={14}
            value={edit.x11_display ?? ''}
            onChange={(event) => setEdit({ ...edit, x11_display: event.target.value })}
          />
        </label>
      )}
    </>
  )
  // D123a: the running shell's forwarding, and whether an X server answers on its display.
  const wanted = server.x11 ? server.x11_display : null
  const x11State =
    server.shell !== 'running' ? null : wanted !== server.shell_x11 ? (
      <>
        <span className="muted small">Takes effect in a new shell.</span>
        <button onClick={() => void newShell(true)}>New shell</button>
      </>
    ) : server.shell_x11 && server.x11_ready === false ? (
      <>
        <span className="warn small" role="alert">
          No X server answers on {server.shell_x11}. Start Xming; windows open once it runs.
        </span>
        <button className="link" onClick={() => void onChanged()}>
          Check again
        </button>
      </>
    ) : server.shell_x11 ? (
      <span className="muted small">Windows open on {server.shell_x11}.</span>
    ) : null
  const login = step !== null && (
    <div className="server-login" role="group" aria-label={`Log in to ${server.name}`}>
      {step.kind === 'host_key' ? (
        <>
          <p>
            {server.name}'s host key is not known on this computer yet. Compare its fingerprint with the one the
            server's administrators publish before you trust it.
          </p>
          <p>
            <code className="fingerprint">{step.fingerprint}</code> <span className="muted small">({step.algorithm})</span>
          </p>
          <div className="buttons">
            <button className="primary" disabled={busy} onClick={() => void follow(api.remoteTrust(step.login!))}>
              Trust and continue
            </button>
            <button onClick={() => void cancel()}>Cancel</button>
          </div>
        </>
      ) : (
        <form
          autoComplete="off"
          onSubmit={(event) => {
            event.preventDefault()
            void follow(api.remoteAnswer(step.login!, answers))
          }}
        >
          {(step.banner || step.instructions || step.name) && (
            <pre className="server-banner">{[step.banner, step.name, step.instructions].filter(Boolean).join('\n')}</pre>
          )}
          {step.prompts.map((prompt, index) => (
            <label key={index} className="field">
              <span>{prompt.text.trim() || 'Answer'}</span>
              <input
                ref={index === 0 ? firstInput : undefined}
                type={prompt.echo ? 'text' : 'password'}
                autoComplete={/code|otp|token|verification/i.test(prompt.text) ? 'one-time-code' : 'off'}
                value={answers[index] ?? ''}
                onChange={(event) => setAnswers(answers.map((a, i) => (i === index ? event.target.value : a)))}
              />
            </label>
          ))}
          <p className="muted small">Sent once to {server.name}; never saved. The app does not try again by itself.</p>
          <div className="buttons">
            <button type="submit" className="primary" disabled={busy}>
              Send
            </button>
            <button type="button" onClick={() => void cancel()}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </div>
  )

  return (
    <section className="side-pane" hidden={!open}>
      <div className="claude-head">
        <strong>{server.name}</strong>
        {server.connected ? (
          <span className="muted small" title={`Logged in at ${since(server.since)}`}>
            {account}
          </span>
        ) : (
          <span className="muted small">Not logged in</span>
        )}
        <span className="spacer" />
        {server.connected && (
          <button
            onClick={onImportHere}
            title="Import or inspect outputs from the terminal's current directory"
          >
            Import from here
          </button>
        )}
        {server.connected && (
          <button onClick={onArchive} title="Copy this investigation's calculations to long-term storage (D315)">
            Archive…
          </button>
        )}
        {server.connected && <button onClick={() => void logOut()}>Log out</button>}
      </div>
      {server.id === 'saga' && server.connected && <SagaJobs serverId={server.id} />}
      {server.id === 'saga' && <StandingRules />}
      {server.connected && (
        <div className="server-cwd" data-testid="server-cwd">
          {server.tracked || cwd ? (
            <>
              <span className="muted small">Current directory</span> <code>{cwd ?? '…'}</code>
            </>
          ) : (
            <span className="muted small">This shell does not report its current directory.</span>
          )}
          {server.inspect && (
            <span
              className="muted small"
              title="inspect opens the files in the Inspect window, without importing them; several (inspect *.log) are stepped through with Next. scans opens them in the scan editor to join into one path (scans *scan*.log)"
            >
              {' '}
              · type <code>inspect FILE</code> to look at a file here, <code>scans FILE…</code> to join scans
            </span>
          )}
        </div>
      )}
      {server.connected && (
        <div className="server-writes" data-testid="server-writes">
          {server.claude_writes ? (
            <div className="server-writes-on" role="status">
              <span title={WRITES_HINT}>Claude may add new files on this server. No edits, deletes or commands.</span>{' '}
              <button onClick={() => void claudeWrites(false)}>Stop</button>
            </div>
          ) : (
            <label className="check" title={WRITES_HINT}>
              <input type="checkbox" checked={false} onChange={() => void claudeWrites(true)} /> Let Claude add new
              files on this server (no edits, deletes or commands)
            </label>
          )}
          {server.claude_written.length > 0 && (
            <details>
              <summary className="muted small">Written by Claude ({server.claude_written.length})</summary>
              <ul className="written-list">
                {server.claude_written.map((file) => (
                  <li key={file.path}>
                    <code>{file.path}</code>{' '}
                    <span className="muted small">
                      {since(file.time)}
                      {file.based_on && (
                        <>
                          {' '}
                          · copy of <code>{file.based_on}</code>
                        </>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
      {server.connected && (
        <div className="server-x11" data-testid="server-x11">
          {x11Fields}
          {changed && (
            <button onClick={() => void save()} disabled={busy}>
              Save
            </button>
          )}
          {!changed && x11State}
          {error && (
            <span role="alert" className="error small">
              {error}
            </span>
          )}
        </div>
      )}
      {!server.connected && (
        <div className="claude-intro">
          {server.lost && (
            <p role="alert" className="error">
              {server.lost}
            </p>
          )}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          {login || (
            <>
              <p>
                Log in with your password and one-time code. The connection stays open in the background, so closing
                and starting Chembook3D again keeps you logged in; a restart of the computer or a lost network needs a
                new login.
              </p>
              <div className="server-fields">
                <label className="field">
                  <span>User name</span>
                  <input
                    value={edit.username}
                    autoComplete="username"
                    onChange={(event) => setEdit({ ...edit, username: event.target.value })}
                  />
                </label>
                <label className="field">
                  <span>Host</span>
                  <input value={edit.host} onChange={(event) => setEdit({ ...edit, host: event.target.value })} />
                </label>
                <label className="field">
                  <span>Port</span>
                  <input
                    type="number"
                    min={1}
                    max={65535}
                    value={edit.port}
                    onChange={(event) => setEdit({ ...edit, port: Number(event.target.value) })}
                  />
                </label>
                <label className="field">
                  <span>Name</span>
                  <input value={edit.name} onChange={(event) => setEdit({ ...edit, name: event.target.value })} />
                </label>
              </div>
              <div className="server-x11 plain" title="Forward windows such as Molden's to an X server on this computer (Xming)">
                {x11Fields}
              </div>
              <div className="buttons">
                <button className="primary" disabled={busy || !edit.username.trim()} onClick={logIn}>
                  Log in
                </button>
                {changed && (
                  <button onClick={() => void save()} disabled={busy}>
                    Save
                  </button>
                )}
                <span className="spacer" />
                <button className="link" onClick={() => void remove()}>
                  Remove from the list
                </button>
              </div>
            </>
          )}
        </div>
      )}
      <div
        className="claude-terminal"
        ref={host}
        hidden={!server.connected}
        data-testid="server-terminal"
      />
      {server.connected && ended && (
        <div className="claude-ended" role="status">
          <span>{ended}</span>
          <div className="buttons">
            {server.shell === 'ended' ? (
              <button className="primary" onClick={() => void newShell()}>
                New shell
              </button>
            ) : (
              <button onClick={() => void attach()}>Reconnect</button>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
