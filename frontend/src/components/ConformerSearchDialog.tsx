import { useEffect, useState } from 'react'
import { api, type CloudJob, type ConformerPlan, type LocalJob, type Node } from '../api'
import { Modal } from './Modal'
import { errorText } from '../util'

/** D318d, FR-LOC-26, FR-CLOUD-16: a CREST conformer search of a node's structure. The level
 * (GFN2-xTB with the ALPB solvent of the node's level when xTB knows it, or g-xTB in gas phase;
 * a level that cannot run is greyed with the reason), the charge and multiplicity the node has,
 * the energy window, and where it runs: on this computer (Linux, with CREST in the local tools;
 * not native Windows) or in a Claude Code cloud session. Nothing is imported by itself: the
 * ensemble is opened in the CREST import preview from Local jobs or Cloud jobs. */
// oxlint-disable-next-line complexity
export function ConformerSearchDialog({
  node,
  onClose,
  onStarted,
  onSettings,
}: {
  node: Node
  onClose: () => void
  onStarted: (where: 'local' | 'cloud', job: LocalJob | CloudJob) => void
  /** Settings › Local calculations, where the tools are updated and g-xTB installed */
  onSettings?: () => void
}) {
  const [plan, setPlan] = useState<ConformerPlan | null>(null)
  const [level, setLevel] = useState<'gfn2' | 'gxtb'>('gfn2')
  const [where, setWhere] = useState<'local' | 'cloud' | null>(null)
  const [window, setWindow] = useState('6')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    api.conformerPlan(node.id).then(
      (found) => {
        if (cancelled) return
        setPlan(found)
        setWindow(String(found.window))
        // This computer when it can run CREST, else the cloud session
        const first = found.where.find((w) => w.available) ?? found.where[0]
        setWhere(first.value)
      },
      (err: unknown) => !cancelled && setError(errorText(err)),
    )
    return () => {
      cancelled = true
    }
  }, [node.id])

  const placeOf = (value: 'local' | 'cloud') => plan?.where.find((w) => w.value === value)
  const levelHere = (value: 'gfn2' | 'gxtb') => {
    const found = plan?.levels.find((l) => l.value === value)
    if (!found) return { available: false, reason: null as string | null }
    if (where === 'local') return { available: found.local_available, reason: found.local_reason }
    return { available: true, reason: null }
  }
  const chosenLevel = plan?.levels.find((l) => l.value === level) ?? null
  const size = Number(window)
  const windowOk = Number.isFinite(size) && size > 0 && plan !== null && size <= plan.max_window
  const place = where ? placeOf(where) : null
  const canStart = plan !== null && where !== null && Boolean(place?.available) && levelHere(level).available && windowOk && !busy

  const start = () => {
    if (!canStart || !where) return
    setBusy(true)
    setError(null)
    api.startConformerSearch({ node_id: node.id, level, window: size, where }).then(
      (done) => {
        setBusy(false)
        if (done.start_error) {
          // A cloud job that could not start stays a draft; say why here and keep the dialog
          setError(`The job is written but its session did not start: ${done.start_error}`)
          onStarted(done.where, done.job)
          return
        }
        onStarted(done.where, done.job)
        onClose()
      },
      (err: unknown) => {
        setBusy(false)
        setError(errorText(err))
      },
    )
  }

  return (
    <Modal
      title={`Conformer search of “${node.label || 'Unnamed'}”`}
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button className="primary" disabled={!canStart} onClick={start} title="Start the CREST conformer search (D318)">
            {busy ? 'Starting…' : 'Start'}
          </button>
        </>
      }
    >
      <p>
        CREST samples the conformers of the structure with metadynamics and keeps those within the energy window of the lowest. The ensemble
        is not imported by itself: Local jobs or Cloud jobs opens it in the CREST import preview, where you choose the conformers to keep.
      </p>
      {plan && (
        <>
          <div className="fields">
            <div className="field" role="radiogroup" aria-label="Level">
              <span>Level</span>
              {plan.levels.map((l) => {
                const here = levelHere(l.value)
                return (
                  <label key={l.value} className={here.available ? undefined : 'muted'} title={here.reason ?? undefined}>
                    <input
                      type="radio"
                      name="conformer-level"
                      checked={level === l.value}
                      disabled={!here.available}
                      onChange={() => setLevel(l.value)}
                    />{' '}
                    {l.label}
                    {l.value === 'gfn2' ? ' (default)' : ''}
                    {!here.available && here.reason && <small className="muted"> — {here.reason}</small>}
                  </label>
                )
              })}
            </div>
            <p className="small" aria-label="Solvent">
              Solvent: {level === 'gfn2' && chosenLevel?.solvent ? `ALPB(${chosenLevel.solvent})` : 'none (gas phase)'}.{' '}
              {chosenLevel?.solvent_note}
            </p>
            <p className="small" aria-label="Charge and multiplicity">
              Charge {plan.charge}, multiplicity {plan.multiplicity} (the node’s), {plan.atoms} atoms.
            </p>
            <label className="field">
              <span>Energy window (kcal/mol)</span>
              <input
                type="number"
                aria-label="Energy window"
                min={0.1}
                max={plan.max_window}
                step={0.5}
                value={window}
                onChange={(event) => setWindow(event.target.value)}
              />
              {!windowOk && <small role="alert">Between 0 and {plan.max_window} kcal/mol.</small>}
            </label>
            <div className="field" role="radiogroup" aria-label="Where">
              <span>Where</span>
              {plan.where.map((w) => (
                <label key={w.value} className={w.available ? undefined : 'muted'} title={w.reason ?? undefined}>
                  <input
                    type="radio"
                    name="conformer-where"
                    checked={where === w.value}
                    disabled={!w.available}
                    onChange={() => setWhere(w.value)}
                  />{' '}
                  {w.label}
                  {w.value === 'local' && w.available ? ` (CREST ${plan.crest_version})` : ''}
                  {!w.available && w.reason && <small className="muted"> — {w.reason}</small>}
                </label>
              ))}
            </div>
          </div>
          {where === 'cloud' && (
            <p className="muted small">
              The cloud session installs xTB and CREST{level === 'gxtb' ? ' and the g-xTB build' : ''}, runs the search on the structure and
              returns the ensemble, its energies and the log. It needs Claude Code signed in, this investigation linked to a GitHub repository
              and the Claude GitHub App on it; minutes to hours.
            </p>
          )}
          {placeOf('local') && !placeOf('local')!.available && onSettings && !plan.where.find((w) => w.value === 'local')!.reason?.includes('Windows') && (
            <p className="small">
              <button className="link" onClick={onSettings}>
                Open Settings › Local calculations
              </button>
            </p>
          )}
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}
