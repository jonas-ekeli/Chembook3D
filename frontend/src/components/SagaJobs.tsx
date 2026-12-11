import { useCallback, useEffect, useState } from 'react'
import { api, type SagaPauseState, type SagaStopAll } from '../api'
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
