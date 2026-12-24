import { useCallback, useEffect, useState } from 'react'
import { api, type SagaLeaseState, type SagaPauseState, type SagaStopAll, type SagaTakeOver } from '../api'
import { errorText } from '../util'
import { Modal } from './Modal'

// D312e, A226 (5)(6): the person's Pause, Resume and Stop all for Saga jobs, in the Saga tab
// (ServerPanel.tsx). The state is read when the section shows and after each action, never on
// a timer. Stop all… asks first (NFR-UX-01), listing what it will stop, and says it pauses first.

export function SagaJobs({ serverId }: { serverId: string }) {
  const [state, setState] = useState<SagaPauseState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [asking, setAsking] = useState(false)
  const [result, setResult] = useState<SagaStopAll | null>(null)

  const load = useCallback(async () => {
    try {
      setState(await api.sagaPauseState(serverId))
    } catch (err) {
      setError(errorText(err))
    }
  }, [serverId])
  useEffect(() => {
    void load()
  }, [load])

  async function run(action: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (err) {
      setError(errorText(err))
    }
    await load()
    setBusy(false)
  }

  const jobs = state?.jobs ?? []
  const paused = state?.paused === true
  const close = () => {
    setAsking(false)
    setResult(null)
  }
  const stopAll = async () => {
    setBusy(true)
    setError(null)
    try {
      setResult(await api.stopAllSagaJobs(serverId))
    } catch (err) {
      setError(errorText(err))
      setAsking(false)
    }
    await load()
    setBusy(false)
  }

  return (
    <div className="saga-jobs" data-testid="saga-jobs">
      <SagaLease serverId={serverId} />
      {paused && (
        <div className="notice warn" role="status">
          <strong>Saga jobs are paused</strong>
          <div className="small">
            No new job is submitted, by Claude or from the app, until you resume. Jobs already queued or running go
            on.
          </div>
        </div>
      )}
      <div className="saga-jobs-row">
        <span className="muted small">Saga jobs</span>
        {paused ? (
          <button disabled={busy} onClick={() => void run(() => api.resumeSagaJobs(serverId))}>
            Resume
          </button>
        ) : (
          <button
            disabled={busy}
            title="Refuse every new Saga job submission, by Claude or from the app, until you resume"
            onClick={() => void run(() => api.pauseSagaJobs(serverId))}
          >
            Pause
          </button>
        )}
        <button
          className="danger"
          disabled={busy}
          onClick={() => {
            setAsking(true)
            void load() // the list as it is now, not as the section first found it
          }}
        >
          Stop all…
        </button>
        {(error ?? state?.error) && <span className="muted small">{error ?? state?.error}</span>}
      </div>
      {asking && (
        <Modal
          title="Stop all Saga jobs?"
          onClose={close}
          actions={
            result ? (
              <button className="primary" onClick={close}>
                Close
              </button>
            ) : (
              <>
                <button onClick={close}>Cancel</button>
                <button className="danger" disabled={busy} onClick={() => void stopAll()}>
                  {busy ? 'Stopping…' : 'Stop all'}
                </button>
              </>
            )
          }
        >
          {result ? (
            <>
              {result.pause_error ? (
                <p role="alert">Saga jobs could not be paused: {result.pause_error}</p>
              ) : (
                <p>Saga jobs are paused.</p>
              )}
              {result.jobs.length === 0 && <p className="muted">There were no unfinished jobs.</p>}
              <ul>
                {result.jobs.map((job) => (
                  <li key={job.attempt} data-outcome={job.outcome}>
                    {job.name} ({job.investigation}, job {job.job_id}): <strong>{job.outcome}</strong>
                    {job.detail && <span className="muted small"> {job.detail}</span>}
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <>
              <p>It pauses Saga jobs first, so nothing new is submitted, then stops each of these.</p>
              {jobs.length === 0 ? (
                <p className="muted">There are no unfinished jobs, so Stop all just pauses.</p>
              ) : (
                <ul>
                  {jobs.map((job) => (
                    <li key={job.attempt}>
                      {job.name} ({job.investigation}): {job.state}, job {job.job_id}
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </Modal>
      )}
    </div>
  )
}

/** A last look in local time: the time today, else the date and time. */
function lookText(iso: string): string {
  const when = new Date(iso)
  const time = when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  return when.toDateString() === new Date().toDateString() ? time : `${when.toLocaleDateString()} ${time}`
}

// D320c-d, D320f: which computer follows the open investigation's Saga jobs. Take over (with a
// warning while the other computer's lease has not lapsed) and Hand over are the person's only;
// read when the section shows and after each action.
// oxlint-disable-next-line complexity
function SagaLease({ serverId }: { serverId: string }) {
  const [state, setState] = useState<SagaLeaseState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [warning, setWarning] = useState(false)
  const [taken, setTaken] = useState<SagaTakeOver | null>(null)

  const load = useCallback(async () => {
    try {
      setState(await api.sagaLease(serverId))
    } catch {
      setState(null) // no investigation open
    }
  }, [serverId])
  useEffect(() => {
    void load()
  }, [load])

  async function run(action: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (err) {
      setError(errorText(err))
    }
    setWarning(false)
    await load()
    setBusy(false)
  }
  const takeOver = (force: boolean) => run(async () => setTaken(await api.takeSagaLease(serverId, force)))

  if (!state || (state.error && !error)) return null
  const lease = state.lease
  const other = lease && !lease.mine && !lease.released
  const following = lease && lease.mine && !lease.released && !state.handed_over
  const takeButton = (
    <button
      disabled={busy}
      onClick={() => (other && !lease.lapsed ? setWarning(true) : void takeOver(false))}
      title="Follow these Saga jobs on this computer; jobs Saga knows that this folder lacks are recovered"
    >
      Take over
    </button>
  )
  return (
    <div className="saga-lease" data-testid="saga-lease">
      {following ? (
        <div className="saga-jobs-row">
          <span className="small">This computer follows these Saga jobs</span>
          <button
            disabled={busy}
            title="Stop following them here, sync, and let another computer continue them"
            onClick={() => void run(() => api.handOverSagaLease(serverId))}
          >
            Hand over
          </button>
        </div>
      ) : other ? (
        <div className="notice warn saga-jobs-row" role="status">
          <span className="small">
            Saga jobs followed by <strong>{lease.name}</strong>, last look {lookText(lease.renewed)}
            {lease.lapsed && ' (lapsed)'}
          </span>
          {takeButton}
        </div>
      ) : state.handed_over || lease?.released ? (
        <div className="saga-jobs-row">
          <span className="muted small">
            {state.handed_over
              ? 'This computer handed these Saga jobs over.'
              : `Handed over by ${lease?.name ?? 'another computer'}.`}
          </span>
          {takeButton}
        </div>
      ) : null}
      {state.playgrounds.map((found) => (
        <div key={`${found.playground}-${found.name}`} className="muted small">
          Saga jobs of playground “{found.playground}” run on {found.mine ? 'this computer' : found.name}.
        </div>
      ))}
      {taken && (
        <div className="muted small" role="status">
          Took over.{' '}
          {taken.recovered.length
            ? `Recovered ${taken.recovered.length} job${taken.recovered.length === 1 ? '' : 's'} from Saga.`
            : 'Nothing to recover from Saga.'}
          {taken.skipped.map((s) => ` ${s.attempt.slice(0, 8)}: ${s.reason}.`).join('')}
          {taken.error && ` ${taken.error}`}
        </div>
      )}
      {error && (
        <div className="muted small" role="alert">
          {error}
        </div>
      )}
      {warning && lease && (
        <Modal
          title="Take over Saga jobs?"
          onClose={() => setWarning(false)}
          actions={
            <>
              <button onClick={() => setWarning(false)}>Cancel</button>
              <button className="danger" disabled={busy} onClick={() => void takeOver(true)}>
                {busy ? 'Taking over…' : 'Take over'}
              </button>
            </>
          }
        >
          <p>
            {lease.name} is still following these Saga jobs (last look {lookText(lease.renewed)}). After you take over,
            it can no longer prepare, submit, stop or import them; jobs already queued or running go on.
          </p>
          <p className="muted">Hand over on {lease.name} is the safer way when you can reach it.</p>
        </Modal>
      )}
    </div>
  )
}
