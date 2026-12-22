import { useEffect, useState } from 'react'
import { api, type ClaudeRequest } from '../api'
import { Modal } from './Modal'
import { errorText } from '../util'

const TITLES: Record<string, string> = {
  submit_prepared_job: 'Submit the prepared Gaussian job?',
  saga_exception: 'Allow an exception to the Saga job order?',
  dissolve_group: 'Claude asks to dissolve a group',
  remove_coordinates: 'Claude asks to remove coordinates',
}

/** D91: Claude cannot delete anything itself; it asks, and this dialog is where the user
 * decides. Closing the dialog refuses. */
export function ClaudeRequestDialog({
  request,
  onError,
}: {
  request: ClaudeRequest
  onError: (message: string) => void
}) {
  const [busy, setBusy] = useState(false)
  // D303d: the user picks one of the named ways; Claude's suggestion is shown, never preselected
  const [picked, setPicked] = useState<string | null>(null)
  const choices = request.choices ?? []
  const [left, setLeft] = useState(Math.round(request.seconds_left))
  useEffect(() => {
    const timer = setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000)
    return () => clearInterval(timer)
  }, [])

  const answer = (confirm: boolean) => {
    if (busy) return
    setBusy(true)
    api.answerClaude(request.id, confirm, confirm ? picked : null).then(
      (answered) => {
        setBusy(false)
        if (answered.status === 'failed') onError(`Claude's request failed: ${answered.error}`)
        // D303e: done, but Slurm did not confirm that the job was stopped
        else if (answered.result?.stop_unconfirmed) onError(answered.result.stop_unconfirmed)
      },
      (err: unknown) => {
        setBusy(false)
        onError(errorText(err))
      },
    )
  }

  return (
    <Modal
      above
      title={TITLES[request.action] ?? 'Claude asks to delete'}
      onClose={() => answer(false)}
      actions={
        <>
          <button disabled={busy} onClick={() => answer(false)}>
            Refuse
          </button>
          <button
            className="danger"
            disabled={busy || (choices.length > 0 && picked === null)}
            onClick={() => answer(true)}
          >
            {request.action === 'submit_prepared_job' ? 'Submit job' : 'Confirm'}
          </button>
        </>
      }
    >
      <p>{request.summary}.</p>
      {request.preview && (
        <details>
          <summary>Review Gaussian input</summary>
          <pre style={{ maxHeight: '40vh', overflow: 'auto' }}>{request.preview}</pre>
        </details>
      )}
      {request.reason && <p>Claude's reason: {request.reason}</p>}
      {choices.length > 0 && (
        <fieldset className="choice" aria-label="Your choice">
          <legend>Pick one</legend>
          {choices.map((c) => (
            <label className="check" key={c.value}>
              <input
                type="radio"
                name={`claude-choice-${request.id}`}
                value={c.value}
                checked={picked === c.value}
                onChange={() => setPicked(c.value)}
              />
              <span>
                <strong>{c.label}</strong>
                {request.suggested === c.value && ' (Claude suggests this)'}
                <br />
                <span className="muted">{c.consequence}</span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <p className="muted">
        Nothing changes unless you confirm. Without an answer this is refused in {left} s.
      </p>
    </Modal>
  )
}
