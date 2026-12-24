import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  api,
  ApiError,
  type ArchiveApplied,
  type ArchivePlan,
  type ArchiveReport,
  type ArchiveRun,
  type ArchiveSent,
  type ArchiveState,
  type ArchiveUndo,
  type HistoryEntry,
  type RemoteServer,
} from '../api'
import { LOCATION_HINT, serverPath, setTick, tickLists, type Ticks } from '../archive'
import { byteSize, downloadBlob, errorText } from '../util'
import { Modal } from './Modal'

const STATE_TEXT: Record<string, string> = {
  new: 'not written',
  written: 'script written, not applied',
  applied: 'applied',
  discarded: 'discarded',
}

const JOB_STATE: Record<string, string> = {
  ready: 'Ready to apply',
  skipped: 'Skipped',
  applied: 'Applied already',
}

/** D315, A229: the Archive window. It plans where an investigation's calculations go in long-term
 * storage, writes the bash script the person runs in the cluster's terminal, and applies the
 * report the script wrote. Nothing is deleted, and the script never overwrites. */
// oxlint-disable-next-line complexity
export function ArchiveWindow({
  servers,
  serverId,
  runId,
  onClose,
  onChanged,
}: {
  servers: RemoteServer[]
  /** The server to start with (the tab it was opened from, or the one a report came from). */
  serverId?: string | null
  /** A run to open at its Apply report (the terminal named its report). */
  runId?: number | null
  onClose: () => void
  /** The investigation changed (outputs' origins), so the page reloads. */
  onChanged: () => void
}) {
  const loggedIn = servers.filter((s) => s.connected)
  const [server, setServer] = useState(
    serverId && servers.some((s) => s.id === serverId) ? serverId : (loggedIn[0]?.id ?? ''),
  )
  const [state, setState] = useState<ArchiveState | null>(null)
  const [location, setLocation] = useState('')
  const [ticks, setTicks] = useState<Ticks>({})
  const [plan, setPlan] = useState<ArchivePlan | null>(null)
  const [levels, setLevels] = useState<string[]>([]) // D316: ticked composite level keys
  const [selected, setSelected] = useState<number | null>(runId ?? null)
  const [written, setWritten] = useState<string[] | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<ArchiveRun | null>(null)
  const [discarding, setDiscarding] = useState<ArchiveRun | null>(null)

  const load = useCallback(
    () =>
      api.archiveState().then(
        (found) => {
          setState(found)
          return found
        },
        (err: unknown) => {
          setError(errorText(err))
          return null
        },
      ),
    [],
  )
  useEffect(() => {
    void load()
  }, [load])
  // The remembered folder of the chosen server fills the field until the person types.
  const [typed, setTyped] = useState(false)
  useEffect(() => {
    if (!typed) setLocation(state?.locations[server] ?? '')
  }, [state, server, typed])

  const body = (next: Ticks, chosen: string[] = levels) => ({
    server_id: server,
    ...(location.trim() ? { location: location.trim() } : {}),
    ...tickLists(next),
    ...(chosen.length ? { levels: chosen } : {}),
  })
  const run = (what: string, work: () => Promise<void>) => {
    setBusy(what)
    setError(null)
    work()
      .catch((err: unknown) => setError(errorText(err)))
      .finally(() => setBusy(null))
  }
  const makePlan = (next: Ticks, chosen: string[] = levels) =>
    run('plan', async () => {
      setPlan(await api.archivePlan(body(next, chosen)))
      setWritten(null)
    })
  const tick = (path: string, planned: boolean) => {
    const next = setTick(ticks, path, planned)
    setTicks(next)
    makePlan(next)
  }
  // A level ticked or unticked starts the plan again: the file ticks belong to the old plan.
  const tickLevel = (key: string) => {
    const next = levels.includes(key) ? levels.filter((k) => k !== key) : [...levels, key]
    setLevels(next)
    setTicks({})
    makePlan({}, next)
  }
  const write = () =>
    run('write', async () => {
      const made = await api.archiveWrite(body(ticks))
      setWritten(made.next)
      setSelected(made.id)
      await load()
    })

  const runs = state?.runs ?? []
  const chosen = runs.find((r) => r.id === selected && r.state !== 'discarded') ?? null
  const serverName = (id: string) => servers.find((s) => s.id === id)?.name ?? id

  // In place of the window while it is open (one dialog at a time: Escape closes only it).
  if (deleting)
    return (
      <DeleteScriptDialog run={deleting} serverName={serverName(deleting.server_id)} onClose={() => setDeleting(null)} />
    )

  if (discarding)
    return (
      <DiscardRunDialog
        run={discarding}
        serverName={serverName(discarding.server_id)}
        onClose={() => setDiscarding(null)}
        onDone={() => {
          setDiscarding(null)
          void load()
        }}
      />
    )

  return (
    <Modal
      title="Archive to long-term storage"
      wide
      onClose={onClose}
      actions={<button onClick={onClose}>Close</button>}
      note={state ? `${state.archived_outputs} output${state.archived_outputs === 1 ? '' : 's'} archived so far` : undefined}
    >
      <p>
        Copy the calculations of this investigation from the work cluster to long-term storage, sorted as the
        investigation is. Chembook3D writes one script; you run it in the cluster&apos;s terminal. Nothing is
        deleted, and the script never overwrites a file. When it has run, apply its report here: the outputs then
        point to the archive, and the old paths are kept (undo in the history).
      </p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      <section aria-label="Plan" className="archive-plan">
        <h3>1. Plan</h3>
        {loggedIn.length === 0 ? (
          <p className="muted">Log in to a cluster first (the HPC tab); its outputs are listed over that login.</p>
        ) : (
          <div className="fields two-column">
            <label className="field">
              <span>Cluster</span>
              <select
                aria-label="Cluster"
                value={server}
                onChange={(e) => {
                  setServer(e.target.value)
                  setTyped(false)
                  setPlan(null)
                  setTicks({})
                  setLevels([])
                }}
              >
                {loggedIn.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Archive folder</span>
              <input
                aria-label="Archive folder"
                value={location}
                placeholder="/nird/datapeak/NSxxxxK/chembook"
                onChange={(e) => {
                  setTyped(true)
                  setLocation(e.target.value)
                  setPlan(null)
                  setTicks({})
                }}
              />
            </label>
            <p className="muted small wide">{LOCATION_HINT}</p>
          </div>
        )}
        <div className="buttons">
          <button
            className="primary"
            disabled={!server || !location.trim() || busy !== null}
            onClick={() => makePlan(ticks)}
          >
            {busy === 'plan' ? 'Planning…' : 'Plan'}
          </button>
          {plan && plan.counts.jobs > 0 && (
            <button disabled={busy !== null} onClick={write} title="Creates the script as a new file in the terminal's current folder">
              {busy === 'write' ? 'Writing…' : 'Write script'}
            </button>
          )}
        </div>
        {plan && (
          <PlanView
            plan={plan}
            ticks={ticks}
            levels={levels}
            onLevel={tickLevel}
            onTick={tick}
            busy={busy !== null}
          />
        )}
      </section>

      {chosen && (
        <RunView
          key={chosen.id}
          run={chosen}
          serverName={serverName(chosen.server_id)}
          next={written && written.length ? written : null}
          open={chosen.id === runId}
          onChanged={() => {
            void load()
            onChanged()
          }}
        />
      )}

      <section aria-label="Earlier runs" className="archive-runs">
        <h3>Runs</h3>
        {runs.length === 0 ? (
          <p className="muted">No script written yet.</p>
        ) : (
          <ul>
            {runs.map((r) =>
              r.state === 'discarded' ? (
                <li key={r.id} className="muted">
                  Run {r.id} · {serverName(r.server_id)} · {new Date(r.created_at).toLocaleString()} · <code>{r.location}</code> ·{' '}
                  {STATE_TEXT.discarded}
                </li>
              ) : (
                <li key={r.id} aria-current={r.id === selected ? 'true' : undefined}>
                  <button className="link" onClick={() => setSelected(r.id)}>
                    Run {r.id}
                  </button>{' '}
                  · {serverName(r.server_id)} · {new Date(r.created_at).toLocaleString()} · {r.jobs} job
                  {r.jobs === 1 ? '' : 's'}, {r.files} file{r.files === 1 ? '' : 's'} · <code>{r.location}</code> ·{' '}
                  {STATE_TEXT[r.state] ?? r.state}
                  {r.levels.length > 0 && ` · levels: ${r.levels.join('; ')}`}
                  {r.applied_outputs > 0 && ` (${r.applied_outputs} output${r.applied_outputs === 1 ? '' : 's'})`}
                  {r.applied_outputs > 0 && (
                    <>
                      {' '}
                      <button className="quiet" onClick={() => setDeleting(r)}>
                        Make delete script…
                      </button>
                    </>
                  )}
                  {r.applied_outputs === 0 && (
                    <>
                      {' '}
                      <button className="quiet" onClick={() => setDiscarding(r)}>
                        Discard…
                      </button>
                    </>
                  )}
                </li>
              ),
            )}
          </ul>
        )}
      </section>
    </Modal>
  )
}

/** D317: confirm discarding a run that has no standing archive record. Nothing on the server is
 * touched: the script stays there. */
function DiscardRunDialog({
  run,
  serverName,
  onClose,
  onDone,
}: {
  run: ArchiveRun
  serverName: string
  onClose: () => void
  onDone: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const confirm = () => {
    setBusy(true)
    setError(null)
    api.archiveDiscard(run.id).then(onDone, (err: unknown) => {
      setError(errorText(err))
      setBusy(false)
    })
  }
  return (
    <Modal
      title={`Discard run ${run.id}?`}
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button className="danger" disabled={busy} onClick={confirm}>
            {busy ? 'Discarding…' : 'Discard run'}
          </button>
        </>
      }
    >
      <p>
        Discard run {run.id}? Its report can no longer be applied. The script <code>{run.script_path}</code> stays on{' '}
        {serverName}; delete it there yourself if you like. Nothing is archived until you write and run a new script.
      </p>
      {run.from_this_computer > 0 && (
        <p className="muted">Outputs from this computer that Send outputs already placed in the archive stay there.</p>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </Modal>
  )
}

/** D315d, A229-1, A231: explains the delete script of an applied run, then downloads it. It is only
 * saved on this computer: the person copies it to the cluster and runs it there themselves. */
function DeleteScriptDialog({
  run,
  serverName,
  onClose,
}: {
  run: ArchiveRun
  serverName: string
  onClose: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const download = () => {
    setBusy(true)
    setError(null)
    api.archiveDeleteScript(run.server_id, run.id).then(
      ({ blob, name }) => {
        downloadBlob(blob, name, 10_000)
        setSaved(name)
        setBusy(false)
      },
      (err: unknown) => {
        setError(errorText(err))
        setBusy(false)
      },
    )
  }
  return (
    <Modal
      title="Make a delete script"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>{saved ? 'Close' : 'Cancel'}</button>
          {!saved && (
            <button className="primary" disabled={busy} onClick={download}>
              {busy ? 'Making…' : 'Download delete script'}
            </button>
          )}
        </>
      }
    >
      <p>
        This makes a script that deletes the original files of run {run.id} on {serverName}: only files whose copies
        in the archive were checked by SHA-256 and applied. Chembook3D deletes nothing itself.
      </p>
      <ul>
        <li>The script is downloaded to this computer only. Chembook3D never puts it on the cluster.</li>
        <li>Copy it to the cluster yourself, into any folder outside the archive.</li>
        <li>
          Run it there first without <code>--delete</code>: it only checks, and lists what it would delete and why it
          would keep any other file.
        </li>
        <li>
          To delete, run it with <code>--delete</code> and type the word <code>delete</code> when it asks. Right before
          each file it checks again that the copy and the original still have the same SHA-256; a file that does not
          is kept. Folders are never deleted, and everything it does goes to a log beside it.
        </li>
      </ul>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {saved && (
        <p role="status" data-testid="archive-delete-saved">
          Saved as <code>{saved}</code> in your downloads.
        </p>
      )}
    </Modal>
  )
}

function PlanView({
  plan,
  ticks,
  levels,
  onLevel,
  onTick,
  busy,
}: {
  plan: ArchivePlan
  ticks: Ticks
  levels: string[]
  onLevel: (key: string) => void
  onTick: (path: string, planned: boolean) => void
  busy: boolean
}) {
  const planned = plan.jobs.filter((j) => !j.skipped)
  const left = plan.jobs.filter((j) => j.skipped)
  const { counts } = plan
  return (
    <div aria-label="Plan preview" className="archive-preview">
      {plan.levels.length > 0 && (
        <fieldset className="archive-levels" aria-label="Levels of theory">
          <legend>Levels of theory (optional)</legend>
          <p className="muted small">
            Only the calculations behind the energies at the ticked levels (single point, frequency job, geometry
            optimization). Nothing ticked: every calculation not archived yet.
          </p>
          <ul>
            {plan.levels.map((lv) => (
              <li key={lv.key}>
                <label>
                  <input
                    type="checkbox"
                    checked={levels.includes(lv.key)}
                    disabled={busy}
                    aria-label={`Level ${lv.label}`}
                    onChange={() => onLevel(lv.key)}
                  />{' '}
                  {lv.label}
                </label>{' '}
                <span className="muted small">
                  {lv.jobs} job{lv.jobs === 1 ? '' : 's'}
                </span>
              </li>
            ))}
          </ul>
        </fieldset>
      )}
      <p>
        <strong>
          {counts.jobs} job{counts.jobs === 1 ? '' : 's'}, {counts.files} file{counts.files === 1 ? '' : 's'},{' '}
          {byteSize(counts.bytes)}
        </strong>{' '}
        to <code>{plan.location}</code>
        {counts.from_this_computer > 0 && `; ${counts.from_this_computer} from this computer`}
        {counts.jobs_skipped + counts.outputs_skipped > 0 &&
          `; ${counts.jobs_skipped + counts.outputs_skipped} left out`}
        {counts.outside_levels > 0 &&
          `; ${counts.outside_levels} output${counts.outside_levels === 1 ? '' : 's'} outside the ticked levels, not planned`}
      </p>
      {plan.warnings.length > 0 && (
        <ul className="archive-warnings" aria-label="Warnings">
          {plan.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
      <ul className="archive-tree" aria-label="Job folders">
        {planned.map((job) => {
          const paths = job.outputs.map((o) => serverPath(o.origin)).filter((p): p is string => p !== null)
          return (
            <li key={job.key}>
              <label>
                <input
                  type="checkbox"
                  checked
                  disabled={busy || paths.length === 0}
                  title={
                    paths.length
                      ? 'Untick to leave this whole job out'
                      : 'Outputs from this computer cannot be unticked here'
                  }
                  aria-label={`Job ${job.folder}`}
                  onChange={() => paths.forEach((p) => onTick(p, true))}
                />{' '}
                <code>{job.folder}/</code>
              </label>
              <ul>
                {job.files.map((f) => (
                  <li key={f.name}>
                    <label>
                      <input
                        type="checkbox"
                        checked
                        disabled={busy || f.source === '-' || job.outputs.some((o) => serverPath(o.origin) === f.source)}
                        aria-label={`File ${f.name}`}
                        title={
                          job.outputs.some((o) => serverPath(o.origin) === f.source)
                            ? 'The output itself: untick the job to leave it out'
                            : undefined
                        }
                        onChange={() => onTick(f.source, true)}
                      />{' '}
                      {f.name}
                    </label>{' '}
                    <span className="muted small">
                      {f.size !== null && byteSize(f.size)}
                      {f.source === '-' ? ' · from this computer' : f.why ? ` · ${f.why}` : ''}
                    </span>
                  </li>
                ))}
                {job.choices.map((c) => (
                  <li key={c.source} className="archive-choice">
                    <label>
                      <input
                        type="checkbox"
                        checked={false}
                        disabled={busy || (c.size === null && ticks[c.source] !== 'out')}
                        aria-label={`Add ${c.name}`}
                        onChange={() => onTick(c.source, false)}
                      />{' '}
                      {c.name}
                    </label>{' '}
                    <span className="muted small">
                      also in the folder{c.size !== null ? ` · ${byteSize(c.size)}` : ''}: tick to add
                    </span>
                  </li>
                ))}
                {job.warnings.map((w) => (
                  <li key={w} className="archive-warning">
                    {w}
                  </li>
                ))}
              </ul>
            </li>
          )
        })}
      </ul>
      {left.length > 0 && (
        <>
          <h4>Left out</h4>
          <ul aria-label="Jobs left out">
            {left.map((job) => {
              const paths = job.outputs.map((o) => serverPath(o.origin)).filter((p): p is string => p !== null)
              return (
                <li key={job.key}>
                  {job.skipped === 'unticked' && paths.length > 0 && (
                    <input
                      type="checkbox"
                      checked={false}
                      disabled={busy}
                      aria-label={`Put back ${job.outputs.map((o) => o.name).join(', ')}`}
                      onChange={() => paths.forEach((p) => onTick(p, false))}
                    />
                  )}{' '}
                  <code>{job.outputs.map((o) => o.name).join(', ') || job.folder}</code>{' '}
                  <span className="muted small">{job.skipped}</span>
                </li>
              )
            })}
          </ul>
        </>
      )}
      {plan.skipped.length > 0 && (
        <>
          <h4>Outputs not in this plan</h4>
          <ul aria-label="Outputs not planned">
            {plan.skipped.map((s) => (
              <li key={s.source_file_id}>
                <code>{s.origin}</code> <span className="muted small">{s.reason}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

// oxlint-disable-next-line complexity
function RunView({
  run,
  serverName,
  next,
  open,
  onChanged,
}: {
  run: ArchiveRun
  serverName: string
  next: string[] | null
  /** Check the report at once (the terminal named it). */
  open: boolean
  onChanged: () => void
}) {
  const [sent, setSent] = useState<ArchiveSent | null>(null)
  const [report, setReport] = useState<ArchiveReport | null>(null)
  const [applied, setApplied] = useState<ArchiveApplied | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const go = (what: string, work: () => Promise<void>) => {
    setBusy(what)
    setError(null)
    work()
      .catch((err: unknown) => setError(errorText(err)))
      .finally(() => setBusy(null))
  }
  const check = () =>
    go('report', async () => {
      setApplied(null)
      setReport(await api.archiveReport(run.id))
    })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => (open ? check() : undefined), [])
  const alreadyApplied = run.state === 'applied' && !applied
  const jobs = useMemo(() => report?.jobs ?? [], [report])

  return (
    <section aria-label={`Run ${run.id}`} className="archive-run">
      <h3>
        2. Run {run.id} on {serverName}
      </h3>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <p>
        The script is <code>{run.script_path}</code>. In the {serverName} terminal, go to that folder and type:
      </p>
      <p>
        <code className="archive-command" data-testid="archive-command">
          {run.command}
        </code>{' '}
        <button className="quiet" onClick={() => void navigator.clipboard?.writeText(run.command)}>
          Copy
        </button>
      </p>
      <ol aria-label="Next steps">
        {(next ?? [`In the ${serverName} terminal, run: ${run.command}`]).map((step) => (
          <li key={step}>{step}</li>
        ))}
        <li>It prints a report and writes it beside the script. Then press Apply report here.</li>
      </ol>
      <p className="muted small">
        The script only copies new files (it never overwrites, deletes, moves or changes a file) and checks each copy
        by SHA-256.
      </p>

      {run.from_this_computer > 0 && (
        <div>
          <p>
            {run.from_this_computer} output{run.from_this_computer === 1 ? ' is' : 's are'} from this computer. They
            must be sent to the archive before the script runs.
          </p>
          <button disabled={busy !== null} onClick={() => go('send', async () => setSent(await api.archiveSend(run.id)))}>
            {busy === 'send' ? 'Sending…' : 'Send outputs from this computer'}
          </button>
          {sent && (
            <p role="status">
              {sent.note} Sent {sent.sent.length}, already there {sent.there.length}
              {sent.refused.length > 0 && `, refused ${sent.refused.length}: ${sent.refused.map((r) => `${r.path} (${r.why})`).join('; ')}`}
              .
            </p>
          )}
        </div>
      )}

      <h4>Apply report</h4>
      <div className="buttons">
        <button disabled={busy !== null} onClick={check}>
          {busy === 'report' ? 'Reading…' : 'Check report'}
        </button>
        {report && report.counts.ready > 0 && !applied && (
          <button
            className="primary"
            disabled={busy !== null}
            onClick={() =>
              go('apply', async () => {
                setApplied(await api.archiveApply(run.id))
                onChanged()
              })
            }
          >
            Apply report ({report.counts.ready} job{report.counts.ready === 1 ? '' : 's'})
          </button>
        )}
      </div>
      {alreadyApplied && !report && <p className="muted">This run was applied. Check the report to see it again.</p>}
      {report && (
        <div aria-label="Report preview">
          <p>
            {report.counts.ready} ready, {report.counts.skipped} skipped, {report.counts.applied} applied already
            {report.counts.flagged > 0 && `, ${report.counts.flagged} flagged`}. Only jobs whose every file was copied
            with equal SHA-256 sums are taken.
          </p>
          <ul>
            {jobs.map((job) => (
              <li key={job.folder}>
                <code>{job.folder}/</code> · {JOB_STATE[job.state] ?? job.state}
                {job.why && ` · ${job.why}`}
                {job.flagged.map((f) => (
                  <span key={f} className="archive-flag">
                    {' '}
                    · {f}
                  </span>
                ))}
              </li>
            ))}
          </ul>
        </div>
      )}
      {applied && (
        <p role="status" data-testid="archive-applied">
          {applied.note} {applied.applied.length} job{applied.applied.length === 1 ? '' : 's'} applied
          {applied.skipped.length > 0 && `, ${applied.skipped.length} skipped`}
          {applied.already.length > 0 && `, ${applied.already.length} already applied`}.
        </p>
      )}
    </section>
  )
}

/** D315c: confirm undoing an Apply report from its history entry, after showing which outputs get
 * their old origin back, or what blocks it. */
export function UndoArchiveDialog({
  entry,
  onClose,
  onDone,
}: {
  entry: HistoryEntry
  onClose: () => void
  onDone: (result: ArchiveUndo) => void
}) {
  const [preview, setPreview] = useState<ArchiveUndo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.archiveUndoPreview(entry.id).then(setPreview, (err: unknown) => setError(errorText(err)))
  }, [entry.id])

  const blockers = preview?.blockers ?? []
  const confirm = () => {
    setBusy(true)
    api.undoArchive(entry.id).then(onDone, (err: unknown) => {
      setBusy(false)
      if (err instanceof ApiError && err.blockers && preview) setPreview({ ...preview, blockers: err.blockers })
      else setError(errorText(err))
    })
  }

  return (
    <Modal
      title="Undo the archive report?"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>{blockers.length ? 'Close' : 'Cancel'}</button>
          {preview && !blockers.length && (
            <button className="danger" disabled={busy} onClick={confirm}>
              Undo archive
            </button>
          )}
        </>
      }
    >
      {error && <p className="error">{error}</p>}
      {!preview && !error && <p className="muted">Checking what this changed…</p>}
      {preview && blockers.length > 0 && (
        <>
          <p>This cannot be undone, because the outputs were changed afterwards:</p>
          <ul aria-label="What blocks the undo">
            {blockers.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
        </>
      )}
      {preview && !blockers.length && (
        <>
          <p>These outputs get their old origin back:</p>
          <ul aria-label="What the undo does">
            {preview.files.map((f) => (
              <li key={f.id}>
                {f.name}: <code>{f.now}</code> back to <code>{f.back_to}</code>
              </li>
            ))}
          </ul>
          <p className="muted">
            Nothing on the server changes; the copies in the archive stay. A later run can take these files again. The
            history keeps the report and records the undo.
          </p>
        </>
      )}
    </Modal>
  )
}
