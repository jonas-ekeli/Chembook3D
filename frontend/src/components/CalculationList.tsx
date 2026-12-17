import { useEffect, useState } from 'react'
import {
  api,
  CALCULATION_TYPES,
  type Calculation,
  type CalculationRemoval,
  type CustomBasisSummary,
  type Level,
  type LevelFields,
  type LocalJob,
  scaleText,
  type SourceFile,
  type ThermoModel,
} from '../api'
import { errorText, hartree } from '../util'
import { modeCheckText } from '../localJobs'
import { BasisSetsDialog } from './BasisSets'
import { Modal } from './Modal'

const LEVEL_FIELDS: { key: keyof LevelFields; label: string }[] = [
  { key: 'method', label: 'Method' },
  { key: 'basis', label: 'Basis set' },
  { key: 'dispersion', label: 'Dispersion' },
  { key: 'solvation_model', label: 'Solvation model' },
  { key: 'solvent', label: 'Solvent' },
]

/** FR-CALC-05: level fields can be edited; the parsed values stay visible (P13). */
function LevelEditor({
  calculation,
  levels,
  onSaved,
}: {
  calculation: Calculation
  levels: Level[]
  onSaved: (c: Calculation) => void
}) {
  const current = calculation.level
  const [draft, setDraft] = useState<LevelFields>({
    method: current?.method ?? '',
    basis: current?.basis ?? '',
    dispersion: current?.dispersion ?? '',
    solvation_model: current?.solvation_model ?? '',
    solvent: current?.solvent ?? '',
  })
  const [error, setError] = useState<string | null>(null)
  const parsed = calculation.parsed_level ?? {}
  const changed = LEVEL_FIELDS.some(({ key }) => draft[key] !== (current?.[key] ?? ''))

  return (
    <section aria-label="Level of theory">
      <h4>Level of theory</h4>
      <div className="level-grid">
        {LEVEL_FIELDS.map(({ key, label }) => (
          <label key={key} className="field">
            <span>{label}</span>
            <input
              aria-label={label}
              value={draft[key]}
              onChange={(event) => setDraft({ ...draft, [key]: event.target.value })}
            />
            {calculation.parsed_level && key === 'basis' && parsed.basis_given ? (
              <small className="muted">not in the file; given at import</small>
            ) : (
              calculation.parsed_level &&
              (parsed[key] ?? '') !== draft[key] && (
                <small className="muted">parsed: {String(parsed[key] ?? '') || '—'}</small>
              )
            )}
          </label>
        ))}
      </div>
      {changed && (
        <button
          onClick={() =>
            api.updateCalculation(calculation.id, draft).then(onSaved, (err: unknown) => setError(errorText(err)))
          }
        >
          Save level
        </button>
      )}
      {calculation.type === 'single_point' && (
        <label className="field">
          <span>Geometry level (FR-CALC-04)</span>
          <select
            aria-label="Geometry level"
            value={calculation.geometry_level?.id ?? ''}
            onChange={(event) =>
              api
                .updateCalculation(calculation.id, { geometry_level_id: event.target.value || null })
                .then(onSaved, (err: unknown) => setError(errorText(err)))
            }
          >
            <option value="">Not set</option>
            {levels.map((level) => (
              <option key={level.id} value={level.id}>
                {level.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  )
}

/** FR-FILE-02, FR-FILE-03: the copied file with its origin; name and path are editable. */
function SourceFileBox({ source, onChanged }: { source: SourceFile; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const save = (field: 'origin_device' | 'origin_path' | 'original_name', value: string) => {
    if (value.trim() === source[field]) return
    api.updateSourceFile(source.id, { [field]: value }).then(onChanged, (err: unknown) => setError(errorText(err)))
  }
  return (
    <section aria-label="Source file" className="source-file">
      <h4>Source file</h4>
      <div className="level-grid">
        <label className="field">
          <span>File name</span>
          <input aria-label="File name" defaultValue={source.original_name} onBlur={(e) => save('original_name', e.target.value)} />
        </label>
        <label className="field">
          <span>Device or server</span>
          <input aria-label="Device or server" defaultValue={source.origin_device} onBlur={(e) => save('origin_device', e.target.value)} />
        </label>
        <label className="field wide">
          <span>Original path</span>
          <input aria-label="Original path" defaultValue={source.origin_path} onBlur={(e) => save('origin_path', e.target.value)} />
        </label>
        {source.archived_from && (
          // D315c: the archive took this output; its origin before is kept in the archive record
          <p className="muted small wide archived-was" data-testid="archived-was">
            Was: {source.archived_from.device} <code>{source.archived_from.path}</code>
            {source.archived_from.differs_from_import &&
              ' · the archived output differs from the copy imported (the job may have still been running at import)'}
          </p>
        )}
      </div>
      <p className="muted small">
        Copy: <code>{source.stored_path}</code> · imported {new Date(source.imported_at).toLocaleString()} · SHA-256{' '}
        <code title={source.checksum}>{source.checksum.slice(0, 12)}…</code>
      </p>
      {source.exists ? (
        <div className="buttons">
          <a className="button" href={api.sourceFileUrl(source.id)} download={source.original_name}>
            Download copy
          </a>
          <button onClick={() => api.openSourceFile(source.id).catch((err: unknown) => setError(errorText(err)))}>
            Open
          </button>
          <button onClick={() => api.openSourceFile(source.id, true).catch((err: unknown) => setError(errorText(err)))}>
            Show in folder
          </button>
        </div>
      ) : (
        <p role="alert">The copied file is missing from the investigation folder.</p>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  )
}

/** D163: the model of the printed G and the frequency scale factor of a frequency job. */
function ThermoValues({ thermo }: { thermo: ThermoModel }) {
  const scaled = thermo.scale !== 1
  return (
    <>
      <dt>G model</dt>
      <dd aria-label="Model of the printed G" title={thermo.model_text ?? undefined}>
        {thermo.model ? `${thermo.program}'s ${thermo.model}` : thermo.program}
        {thermo.model_text && <span className="muted small"> ({thermo.model_text})</span>}
      </dd>
      <dt>Frequency scale</dt>
      <dd aria-label="Frequency scale factor">
        <span className="mono">{scaleText(thermo.scale)}</span>
        <span className="muted small">
          {!scaled
            ? ' (unscaled)'
            : thermo.frequencies_scaled
              ? ' (in the printed frequencies, so also in G_qh)'
              : ' (in the printed H and G only; G_qh uses the unscaled frequencies)'}
        </span>
      </dd>
    </>
  )
}

/** Key results of a calculation (FR-CALC-01); also shown by the read-only copy (D79). */
export function ResultValues({
  calculation,
}: {
  calculation: Pick<Calculation, 'result' | 'quasi_harmonic'> & Partial<Pick<Calculation, 'spin' | 'thermo'>>
}) {
  const r = calculation.result
  if (!r) return null
  const spin = calculation.spin
  const thermo = calculation.thermo
  return (
    <dl className="values">
      {/* D153: a correlated method's energy is its own printed total, named here. */}
      <dt>{r.printed?.energy_label ?? 'E(SCF)'}</dt>
      <dd className="mono">{hartree(r.energy, 8)}</dd>
      {r.printed?.bsse && (
        <>
          {/* D161: a counterpoise job's BSSE; its energy above is the corrected total. */}
          <dt>BSSE</dt>
          <dd className="mono" aria-label="Basis set superposition error">
            {hartree(Number(r.printed.bsse), 8)}
          </dd>
        </>
      )}
      {spin && (
        <>
          {/* D162: the spin expectation value, judged before annihilation (W-SPIN). */}
          <dt>⟨S²⟩</dt>
          <dd aria-label="Spin expectation value">
            <span className="mono">{spin.s2.toFixed(4)}</span>
            {spin.after !== null && (
              <>
                {' '}
                before annihilation, <span className="mono">{spin.after.toFixed(4)}</span> after
              </>
            )}
            {spin.ideal !== null && (
              <span className="muted small"> (S(S+1) = {spin.ideal.toFixed(4)})</span>
            )}
            {spin.contaminated && (
              <span title="W-SPIN: more than 10 % from S(S+1); for a singlet, above 0.1">
                {' '}
                ⚠ spin contaminated
              </span>
            )}
          </dd>
        </>
      )}
      {r.optimization_converged !== null && (
        <>
          <dt>Optimization</dt>
          <dd>
            {r.optimization_converged ? 'converged' : 'not converged'}, {r.geometry_count} geometries
          </dd>
        </>
      )}
      {r.zpe !== null && (
        <>
          <dt>ZPE</dt>
          <dd className="mono">{hartree(r.zpe)}</dd>
          <dt>Thermal corr. to H, G</dt>
          <dd className="mono">
            {hartree(r.h_corr)}, {hartree(r.g_corr)}
          </dd>
          <dt>H, G</dt>
          <dd className="mono">
            {hartree(r.h)}, {hartree(r.g)}
          </dd>
          {thermo && <ThermoValues thermo={thermo} />}
          <dt>T, P</dt>
          <dd>
            {r.temperature} K, {r.pressure} atm
          </dd>
          {calculation.quasi_harmonic && (
            <>
              <dt>
                G_qh corr. ({calculation.quasi_harmonic.temperature} K, {calculation.quasi_harmonic.cutoff} cm⁻¹)
              </dt>
              <dd className="mono" aria-label="Quasi-harmonic correction">
                {calculation.quasi_harmonic.correction !== null ? (
                  <>
                    {hartree(calculation.quasi_harmonic.correction)}{' '}
                    <span className="muted small">
                      (printed G corr. {hartree(r.g_corr)}; {calculation.quasi_harmonic.raised_modes} modes raised
                      {calculation.quasi_harmonic.imaginary_excluded
                        ? `, ${calculation.quasi_harmonic.imaginary_excluded} imaginary left out`
                        : ''}
                      )
                    </span>
                  </>
                ) : (
                  <span title={calculation.quasi_harmonic.code ?? undefined}>
                    n/a: {calculation.quasi_harmonic.message}
                  </span>
                )}
              </dd>
            </>
          )}
          <dt>Mass, symmetry number</dt>
          <dd>
            {r.molecular_mass} amu, σ = {r.symmetry_number ?? '—'} ({r.point_group ?? '—'})
          </dd>
        </>
      )}
      {r.mode_check && (
        <>
          <dt>Mode check</dt>
          <dd aria-label="Mode check">{modeCheckText(r.mode_check)}</dd>
        </>
      )}
      {r.frequencies.length > 0 && (
        <>
          <dt>Frequencies</dt>
          <dd>
            {r.frequencies.length} ({r.imaginary_count} imaginary):{' '}
            <span className="mono">
              {r.frequencies
                .slice(0, 12)
                .map((f) => f.toFixed(1))
                .join(', ')}
              {r.frequencies.length > 12 && ', …'}
            </span>{' '}
            cm⁻¹
          </dd>
        </>
      )}
    </dl>
  )
}

/** D94: the saved custom basis sets this calculation's levels use, to open and download. */
function CustomBasisLinks({ calculation, bases }: { calculation: Calculation; bases: CustomBasisSummary[] }) {
  const [open, setOpen] = useState<string | null>(null)
  const names = [
    ...new Set(
      [calculation.level, calculation.geometry_level]
        .filter((level) => level?.program === 'Gaussian')
        .map((level) => level!.basis)
        .filter((name) => bases.some((b) => b.name === name)),
    ),
  ]
  if (names.length === 0) return null
  return (
    <div className="small">
      Custom basis set{names.length > 1 ? 's' : ''}:{' '}
      {names.map((name, i) => (
        <span key={name}>
          {i > 0 && ', '}
          <button className="link" onClick={() => setOpen(name)}>
            {name}
          </button>
        </span>
      ))}
      {open && <BasisSetsDialog initialName={open} onClose={() => setOpen(null)} />}
    </div>
  )
}

function Details({
  calculation,
  levels,
  bases,
  onSaved,
  onChanged,
  minimum,
  onFixMode,
}: {
  calculation: Calculation
  levels: Level[]
  bases: CustomBasisSummary[]
  onSaved: (c: Calculation) => void
  onChanged: () => void
  minimum: boolean
  onFixMode?: (job: LocalJob) => void
}) {
  return (
    <div className="calc-details">
      <p className="muted small">
        {calculation.program} {calculation.program_version}
        {calculation.step_index && calculation.step_count && (
          <> · step {calculation.step_index} of {calculation.step_count}</>
        )}
        {calculation.title && <> · “{calculation.title}”</>}
      </p>
      {calculation.route && <pre className="route">{calculation.route}</pre>}
      <ResultValues calculation={calculation} />
      <LevelEditor key={calculation.level?.id ?? 'none'} calculation={calculation} levels={levels} onSaved={onSaved} />
      <CustomBasisLinks calculation={calculation} bases={bases} />
      {calculation.source_file && <SourceFileBox source={calculation.source_file} onChanged={onChanged} />}
      {minimum && onFixMode && !!calculation.result?.imaginary_count && (
        <FixImaginaryMode calculation={calculation} onStarted={onFixMode} />
      )}
      {calculation.can_be_node_geometry && <UseAsNodeGeometry calculation={calculation} onChanged={onChanged} />}
      <RemoveCalculation calculation={calculation} onRemoved={onChanged} />
    </div>
  )
}

/** D261: a frequency job of a minimum with an imaginary mode, at a level this computer computes
 * frequencies at, can be pushed off it: tries both ways along the mode, the lower one without
 * an imaginary mode kept, and Replace offered when it ends. */
function FixImaginaryMode({ calculation, onStarted }: { calculation: Calculation; onStarted: (job: LocalJob) => void }) {
  const [levels, setLevels] = useState<{ program: string; label: string }[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [started, setStarted] = useState(false)
  useEffect(() => {
    api.localTools().then(
      (tools) => setLevels(tools.fix_mode_levels ?? []),
      () => setLevels([]),
    )
  }, [])
  const level = calculation.level
  const local = levels?.some(
    (l) =>
      l.program.toLowerCase() === (level?.program ?? '').toLowerCase() && l.label.toUpperCase() === (level?.method ?? '').toUpperCase(),
  )
  if (!local) return null
  const lowest = Math.min(...(calculation.result?.frequencies ?? []))
  const start = () => {
    setBusy(true)
    setError(null)
    api
      .startFixMode({ node_id: calculation.node_id, calculation_id: calculation.id })
      .then(
        (job) => {
          setStarted(true)
          onStarted(job)
        },
        (err: unknown) => setError(errorText(err)),
      )
      .finally(() => setBusy(false))
  }
  return (
    <>
      <div className="buttons">
        <button
          disabled={busy || started}
          onClick={start}
          title={`Displace the structure both ways along the ${Math.abs(lowest).toFixed(0)}i cm⁻¹ mode, optimize each with frequencies at this level and keep the lower one without an imaginary mode (D261)`}
        >
          {started ? 'Fix started' : 'Fix imaginary mode'}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </>
  )
}

/** D308: make this calculation's final structure the node's geometry, for when the automatic
 * choice (D100, D246, D305) picked another. */
function UseAsNodeGeometry({ calculation, onChanged }: { calculation: Calculation; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  return (
    <>
      <div className="buttons">
        <button
          disabled={busy}
          title="Make this calculation's final structure the node's geometry. Pick another calculation the same way to change it back; the History records the change."
          onClick={() => {
            setBusy(true)
            api
              .useCalculationGeometry(calculation.node_id, calculation.id)
              .then(
                () => {
                  setError(null)
                  onChanged()
                },
                (err: unknown) => setError(errorText(err)),
              )
              .finally(() => setBusy(false))
          }}
        >
          Use as node geometry
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </>
  )
}

/** D259: remove this calculation, with those stored as sitting on it, after a confirm that
 * lists them. */
function RemoveCalculation({ calculation, onRemoved }: { calculation: Calculation; onRemoved: () => void }) {
  const [asked, setAsked] = useState<CalculationRemoval | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [keep, setKeep] = useState(false)
  const typeOf = (type: string) => (CALCULATION_TYPES[type] ?? type).toLowerCase()
  const remove = () => {
    setBusy(true)
    api
      .removeCalculation(calculation.id, keep)
      .then(
        () => {
          setAsked(null)
          onRemoved()
        },
        (err: unknown) => setError(errorText(err)),
      )
      .finally(() => setBusy(false))
  }
  return (
    <>
      <div className="buttons">
        <button
          className="danger"
          onClick={() => {
            setKeep(false)
            api.calculationRemoval(calculation.id).then(setAsked, (err: unknown) => setError(errorText(err)))
          }}
        >
          Remove…
        </button>
      </div>
      {asked && (
        <Modal
          title="Remove calculation?"
          onClose={() => setAsked(null)}
          actions={
            <>
              <button onClick={() => setAsked(null)}>Cancel</button>
              <button className="danger" disabled={busy} onClick={remove}>
                Remove
              </button>
            </>
          }
        >
          <p>This removes from “{asked.node_label}”, for good:</p>
          <ul aria-label="Calculations removed">
            {[asked.calculation, ...asked.linked].map((c, n) => (
              <li key={c.id}>
                the {typeOf(c.type)} at {c.level ?? 'an unknown level'}
                {c.file && <span className="muted"> ({c.file})</span>}
                {n === 0 && asked.linked.length > 0 && ', and what sits on its geometry:'}
              </li>
            ))}
          </ul>
          {asked.files.length > 0 && (
            <p>
              No other calculation comes from {asked.files.join(', ')}, so {asked.files.length === 1 ? 'its copy goes' : 'their copies go'}{' '}
              too.
            </p>
          )}
          {asked.earlier_coordinates ? (
            <>
              <p>
                The node’s coordinates came from {asked.earlier_coordinates.file ?? 'this import'}, so it gets back the coordinates it
                had before.
              </p>
              <label className="check">
                <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
                Keep the coordinates from {asked.earlier_coordinates.file ?? 'the import'} instead
              </label>
              <p className="muted small">The node keeps its other calculations.</p>
            </>
          ) : (
            <p className="muted small">The node keeps its coordinates and its other calculations.</p>
          )}
          {error && <p role="alert">{error}</p>}
        </Modal>
      )}
      {error && !asked && <p role="alert">{error}</p>}
    </>
  )
}

/** Calculations on a node (FR-CALC-01): type, composite level (D31), key results and warnings. */
export function CalculationList({
  nodeId,
  refreshKey,
  onChanged,
  onLoaded,
  minimum = true,
  onFixMode,
}: {
  nodeId: string
  refreshKey: number
  onChanged: () => void
  /** D261: the node is not a transition state, so an imaginary mode is one to fix */
  minimum?: boolean
  onFixMode?: (job: LocalJob) => void
  /** D179: the list as loaded, for the node panel's stat strip (imaginary frequencies). */
  onLoaded?: (calculations: Calculation[]) => void
}) {
  const [calculations, setCalculations] = useState<Calculation[]>([])
  const [levels, setLevels] = useState<Level[]>([])
  const [bases, setBases] = useState<CustomBasisSummary[]>([])
  const [open, setOpen] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    api.calculations(nodeId).then(
      (found) => {
        setCalculations(found)
        setLoaded(true)
      },
      (err: unknown) => setError(errorText(err)),
    )
    api.levels().then(setLevels, () => undefined)
    api.customBases().then(setBases, () => undefined)
  }, [nodeId, refreshKey])

  useEffect(() => {
    if (loaded) onLoaded?.(calculations)
  }, [loaded, calculations, onLoaded])

  const saved = (updated: Calculation) => {
    setCalculations((list) => list.map((c) => (c.id === updated.id ? updated : c)))
    onChanged()
  }

  if (error) return <p role="alert">{error}</p>
  if (calculations.length === 0) return <p className="muted">No calculations yet. Import an output file onto this node.</p>
  return (
    <ul className="calculations" aria-label="Calculations">
      {calculations.map((c) => (
        <li key={c.id}>
          <button className="calc-row" aria-expanded={open === c.id} onClick={() => setOpen(open === c.id ? null : c.id)}>
            <span className="calc-type">{CALCULATION_TYPES[c.type] ?? c.type}</span>
            <span className="calc-level">
              {c.composite_label}
              {c.level_edited && <span className="badge">edited</span>}
              {c.node_geometry && (
                <span
                  className="badge"
                  title="The node's 3D structure and geometry level come from this calculation (D308)"
                >
                  Node geometry
                </span>
              )}
              {c.mode_follow_end && (
                <span
                  className="badge"
                  title="A short relaxation (the job's method) after following a TS's imaginary mode to this end; converged, no frequencies (D319)"
                >
                  Mode-follow end {c.mode_follow_end === '-' ? '−' : '+'}
                </span>
              )}
              {c.pre_optimization && (
                <span
                  className="badge"
                  title="A later optimization on this node started where this one ended, so it is the node's pre-optimization (D168)"
                >
                  pre-optimization
                </span>
              )}
              {c.merged_from && (
                <span
                  className="badge"
                  title={`Merged from “${c.merged_from.label || 'Untitled node'}” on ${c.merged_from.at.slice(0, 10)}${c.renumbered ? '; its file numbers the atoms otherwise and is read through the match' : ''} (D262)`}
                >
                  from “{c.merged_from.label || 'Untitled node'}”
                </span>
              )}
              {!!c.set_aside?.length && (
                <span
                  className="badge"
                  title={`A merge set it aside at ${c.set_aside.join(', ')}: shown, not counted, while the other node's calculations there remain (D262)`}
                >
                  set aside
                </span>
              )}
              {!!c.parsed_level?.basis_given && (
                <span className="badge" title="The file names no basis set; it was given at import (D104)">
                  basis given
                </span>
              )}
            </span>
            <span className="mono">{hartree(c.result?.energy, 8)}</span>
            {c.result?.g !== null && c.result?.g !== undefined && <span className="mono">G {hartree(c.result.g)}</span>}
            {c.result?.imaginary_count !== null && c.result?.imaginary_count !== undefined && (
              <span>{c.result.imaginary_count} imag.</span>
            )}
            {c.warnings.map((w) => (
              <span key={w.code} className="badge warn" title={w.message}>
                {w.code}
              </span>
            ))}
          </button>
          {open === c.id && (
            <Details
              calculation={c}
              levels={levels}
              bases={bases}
              onSaved={saved}
              minimum={minimum}
              onFixMode={onFixMode}
              onChanged={() => {
                api.calculations(nodeId).then(setCalculations, () => undefined)
                onChanged()
              }}
            />
          )}
        </li>
      ))}
    </ul>
  )
}
