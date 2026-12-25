import { useCallback, useEffect, useRef, useState } from 'react'
import { useTheme } from '../theme'
import {
  api,
  investigationUrl,
  balanceText,
  energyTypeName,
  formatDelta,
  type Canvas,
  type EnergyProfile,
  type Equilibrium,
  type EnergyOptions,
  type EnergyType,
  type ReportedSet,
  type Selectivity,
  type SelectivityFields,
  type SelectivityOutcome,
  type SelectivityResult,
  type Settings,
  type Turnover,
  type TurnoverFields,
  type TurnoverResult,
} from '../api'
import { closesCycle, download, errorText, scientific } from '../util'
import { ProfileChart } from './ProfileChart'
import { Notes, TextField } from './Fields'
import { ConfirmDialog } from './ConfirmDialog'
import { NumberInput } from './AnalysisParts'
import { EquilibriumEditor } from './Equilibrium'
import { EmptyState } from './EmptyState'
import { ReportedComparisonView } from './ReportedEnergies'
import { Icon } from '../icons'
import { PALETTE_KEY, useRequest, type Request } from '../commands'
import { placed } from '../subCanvas'
import { nodeName } from '../names'

// D83: the Analyses view lists the saved selectivities (S7); each one compares outcomes
// realised by TS nodes or groups at one level and energy type (S1–S6).
// D86: it also lists the turnovers, each the TOF of one closed cycle (T1–T5).
// D171: and the conformer equilibria, each the populations and rates of a set of conformers.

const ENERGY_TYPES: EnergyType[] = ['E', 'H', 'G', 'G_qh']
const METHODS = { boltzmann: 'Boltzmann sum', lowest: 'Lowest TS only' } as const

function percent(value: number | null): string {
  return value === null ? 'n/a' : `${value.toFixed(1)} %`
}

/** S1: an outcome is one or more TS nodes, or groups whose members all count. */
function OutcomeRow({
  outcome,
  canvas,
  onChange,
  onRemove,
}: {
  outcome: SelectivityOutcome
  canvas: Canvas
  onChange: (outcome: SelectivityOutcome) => void
  onRemove: () => void
}) {
  const nodes = new Map(canvas.nodes.map((n) => [n.id, n]))
  const groups = new Map(canvas.groups.map((g) => [g.id, g]))
  const memberName = (id: string) => {
    const group = groups.get(id)
    if (group) return `${group.label || 'Group'} (group)`
    const node = nodes.get(id)
    return node ? nodeName(node) : 'a deleted node'
  }
  const free = (id: string) => !outcome.members.includes(id)
  const ts = canvas.nodes.filter((n) => n.role === 'transition_state' && free(n.id))
  const others = canvas.nodes.filter((n) => n.role !== 'transition_state' && free(n.id))
  const freeGroups = canvas.groups.filter((g) => free(g.id))
  const name = outcome.name
  return (
    <tr>
      <td>
        <input
          key={name}
          aria-label="Outcome name"
          defaultValue={name}
          onBlur={(event) => {
            const next = event.target.value.trim()
            if (next && next !== name) onChange({ ...outcome, name: next })
            else event.target.value = name
          }}
        />
      </td>
      <td>
        <ul className="chips" aria-label={`Transition states of ${name}`}>
          {outcome.members.map((id) => (
            <li key={id} className="tag">
              {memberName(id)}
              <button
                className="tag-remove"
                aria-label={`Remove ${memberName(id)} from ${name}`}
                onClick={() => onChange({ ...outcome, members: outcome.members.filter((m) => m !== id) })}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
        <select
          aria-label={`Add to ${name}`}
          value=""
          onChange={(event) => onChange({ ...outcome, members: [...outcome.members, event.target.value] })}
        >
          <option value="" disabled>
            Add a TS or group…
          </option>
          {ts.length > 0 && (
            <optgroup label="Transition states">
              {ts.map((n) => (
                <option key={n.id} value={n.id}>
                  {placed(canvas, n.id, nodeName(n))}
                </option>
              ))}
            </optgroup>
          )}
          {freeGroups.length > 0 && (
            <optgroup label="Groups (all members)">
              {freeGroups.map((g) => (
                <option key={g.id} value={g.id}>
                  {placed(canvas, g.id, g.label || 'Group')}
                </option>
              ))}
            </optgroup>
          )}
          {others.length > 0 && (
            <optgroup label="Other nodes">
              {others.map((n) => (
                <option key={n.id} value={n.id}>
                  {placed(canvas, n.id, nodeName(n))}
                </option>
              ))}
            </optgroup>
          )}
        </select>
      </td>
      <td>
        <NumberInput
          key={String(outcome.experimental)}
          label={`Experimental amount of ${name}`}
          value={outcome.experimental}
          placeholder="—"
          onCommit={(experimental) => onChange({ ...outcome, experimental })}
        />
      </td>
      <td>
        <button className="small icon danger" aria-label={`Remove outcome ${name}`} onClick={onRemove}>
          ×
        </button>
      </td>
    </tr>
  )
}

// oxlint-disable-next-line complexity
function ResultView({
  result,
  settings,
  onSelectNode,
}: {
  result: SelectivityResult
  settings: Settings | null
  onSelectNode: (id: string) => void
}) {
  const unit = settings?.energy_unit ?? 'kcal/mol'
  const lead = result.conformers
  const other = lead === 'boltzmann' ? 'lowest' : 'boltzmann'
  const ok = result.status === 'ok'
  const experiment = result.outcomes.some((o) => o.experimental_percent !== null)
  const ratio = (key: 'boltzmann_percent' | 'lowest_percent' | 'experimental_percent') =>
    result.outcomes.map((o) => (o[key] ?? 0).toFixed(1)).join(' : ')
  const names = result.outcomes.map((o) => o.name).join(' : ')
  const excess = result.excess
  const leadExcess = excess?.[lead]
  return (
    <section aria-label="Selectivity result">
      <h3>Result</h3>
      {result.level_label && (
        <p className="muted small">
          {result.level_label} · {energyTypeName(result.energy_type, result.temperature, result.cutoff, result.standard_state, result.job_temperatures)} · Boltzmann
          factors at {result.temperature} K
          {result.temperature_from_settings ? ' (this investigation’s G_qh temperature, in Settings)' : ''}
          {result.reference_label && <> · free species balanced from {result.reference_label}</>}
        </p>
      )}
      {ok ? (
        <p className="headline" aria-label="Predicted ratio">
          <strong>
            {names} = {ratio(`${lead}_percent`)}
          </strong>
          {leadExcess && (
            <>
              {' '}
              · {excess.label} {leadExcess.value.toFixed(1)} % ({leadExcess.major})
            </>
          )}
          <span className="muted"> · {METHODS[lead]}</span>
        </p>
      ) : (
        <p className="notice" role="status">
          {result.status === 'n/a' ? 'n/a: ' : ''}
          {result.message}
        </p>
      )}
      {result.outcomes.length > 0 && (
        <table className="energy-table selectivity-table" aria-label="Outcomes">
          <thead>
            <tr>
              <th>Outcome</th>
              <th>ΔΔG‡ ({unit})</th>
              <th>Predicted</th>
              <th className="muted">
                {METHODS[other]}: ΔΔG‡
              </th>
              <th className="muted">%</th>
              {experiment && (
                <>
                  <th>Experiment</th>
                  <th>Exp. ΔΔG‡ ({unit})</th>
                </>
              )}
            </tr>
          </thead>
          <tbody>
            {result.outcomes.map((o) => (
              <tr key={o.id}>
                <td>{o.name}</td>
                <td className="num">{formatDelta(o[`${lead}_ddg`], settings)}</td>
                <td className="num">{percent(o[`${lead}_percent`])}</td>
                <td className="num muted">{formatDelta(o[`${other}_ddg`], settings)}</td>
                <td className="num muted">{percent(o[`${other}_percent`])}</td>
                {experiment && (
                  <>
                    <td className="num">{percent(o.experimental_percent)}</td>
                    <td className="num">
                      {o.experimental_percent !== null && o.experimental_ddg === null
                        ? '—'
                        : formatDelta(o.experimental_ddg, settings)}
                    </td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {excess && ok && excess[other] && (
        <p className="muted small">
          {other === 'lowest' ? 'With only the lowest TS' : 'With the Boltzmann sum'}: {excess.label}{' '}
          {excess[other].value.toFixed(1)} % ({excess[other].major})
        </p>
      )}
      {experiment && (
        <p className="small" aria-label="Experiment">
          Experiment: {names} = {ratio('experimental_percent')}
          {excess?.experimental &&
            `, ${excess.label} ${excess.experimental.value.toFixed(1)} % (${excess.experimental.major})`}
        </p>
      )}
      {result.outcomes.some((o) => o.members.length > 0) && (
        <table className="energy-table selectivity-table" aria-label="Transition states">
          <thead>
            <tr>
              <th>Outcome</th>
              <th>Transition state</th>
              {result.reference_id && <th>Free species</th>}
              <th>ΔG from lowest ({unit})</th>
              <th>Share of outcome</th>
              <th>Share of all</th>
            </tr>
          </thead>
          <tbody>
            {result.outcomes.flatMap((o) =>
              o.members.map((m) => (
                <tr key={`${o.id}-${m.node_id}`}>
                  <td>{o.name}</td>
                  <td>
                    <button className="link" onClick={() => onSelectNode(m.node_id)}>
                      {m.label}
                    </button>
                    {m.group_label && <span className="muted"> in {m.group_label}</span>}
                    {m.check && (
                      <span className="check-mark" title={m.check.message} aria-label={m.check.message}>
                        {' '}
                        ⚠
                      </span>
                    )}
                  </td>
                  {result.reference_id && <td>{balanceText(m.species) || '—'}</td>}
                  <td className="num" title={m.message ?? undefined}>
                    {m.value === null ? (m.message ?? 'n/a') : formatDelta(m.relative, settings)}
                  </td>
                  <td className="num">{percent(m.share_in_outcome)}</td>
                  <td className="num">{percent(m.share)}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>
      )}
      {result.notes.length > 0 && (
        <ul className="warnings" aria-label="Result notes">
          {result.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </section>
  )
}

function SelectivityEditor({
  selectivity,
  canvas,
  settings,
  energyOptions,
  refreshKey,
  onSaved,
  onDeleted,
  onSelectNode,
}: {
  selectivity: Selectivity
  canvas: Canvas
  settings: Settings | null
  energyOptions: EnergyOptions | null
  refreshKey: number
  onSaved: (selectivity: Selectivity) => void
  onDeleted: () => void
  onSelectNode: (id: string) => void
}) {
  const [result, setResult] = useState<SelectivityResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  useEffect(() => {
    let current = true
    api.selectivityResult(selectivity.id).then(
      (found) => current && setResult(found),
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [selectivity, refreshKey])

  const save = (fields: SelectivityFields) =>
    api.updateSelectivity(selectivity.id, fields).then(
      (saved) => {
        setError(null)
        onSaved(saved)
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )
  const saveOutcomes = (outcomes: SelectivityOutcome[]) =>
    save({ outcomes: outcomes.map(({ name, members, experimental }) => ({ name, members, experimental })) })

  const level = energyOptions?.levels.find((l) => l.key === selectivity.level)
  const types = level?.types.length ? ENERGY_TYPES.filter((t) => level.types.includes(t) || t === selectivity.energy_type) : ENERGY_TYPES
  const outcomes = selectivity.outcomes
  const referenceKnown =
    canvas.nodes.some((n) => n.id === selectivity.reference_id) ||
    canvas.groups.some((g) => g.id === selectivity.reference_id)
  const freeName = () => {
    for (let n = outcomes.length + 1; ; n++) {
      if (!outcomes.some((o) => o.name === `Outcome ${n}`)) return `Outcome ${n}`
    }
  }

  return (
    <div className="inspector" aria-label="Selectivity">
      <div className="inspector-head">
        <h2>{selectivity.name}</h2>
        <button className="danger" onClick={() => setDeleting(true)}>
          Delete…
        </button>
      </div>
      <section className="fields" aria-label="Selectivity settings">
        <TextField key={selectivity.id} label="Name" value={selectivity.name} onCommit={(name) => save({ name })} />
        <div className="field-pair">
          <label className="field">
            <span>Level of theory</span>
            <select
              aria-label="Selectivity level"
              value={selectivity.level ?? ''}
              onChange={(event) => save({ level: event.target.value || null })}
            >
              {!level && (
                <option value="">{selectivity.level ? 'A level no longer listed' : 'Choose…'}</option>
              )}
              {energyOptions?.levels.map((l) => (
                <option key={l.key} value={l.key}>
                  {l.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Energy</span>
            <select
              aria-label="Selectivity energy type"
              value={selectivity.energy_type}
              onChange={(event) => save({ energy_type: event.target.value as EnergyType })}
            >
              {types.map((t) => (
                <option key={t} value={t}>
                  {energyTypeName(t, result?.temperature, result?.cutoff, result?.standard_state, result?.job_temperatures)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="field-pair">
          <label className="field">
            <span>Temperature (K)</span>
            <NumberInput
              key={String(selectivity.temperature)}
              label="Selectivity temperature"
              value={selectivity.temperature}
              positive
              placeholder={`${settings?.qh_temperature ?? 298.15} (investigation)`}
              onCommit={(temperature) => save({ temperature })}
            />
          </label>
          <label className="field">
            <span>Conformers of an outcome</span>
            <select
              aria-label="Conformers"
              value={selectivity.conformers}
              onChange={(event) => save({ conformers: event.target.value as Selectivity['conformers'] })}
            >
              <option value="boltzmann">Boltzmann sum over all its TSs (Curtin–Hammett)</option>
              <option value="lowest">Only its lowest TS</option>
            </select>
          </label>
        </div>
        <label className="field">
          <span>For two outcomes, show</span>
          <select
            aria-label="Excess"
            value={selectivity.excess}
            onChange={(event) => save({ excess: event.target.value as Selectivity['excess'] })}
          >
            <option value="ee">ee (enantiomers)</option>
            <option value="de">de (diastereomers)</option>
            <option value="none">the ratio only</option>
          </select>
        </label>
        <label className="field">
          <span>Free species balanced from</span>
          <select
            aria-label="Selectivity reference"
            value={selectivity.reference_id ?? ''}
            onChange={(event) => save({ reference_id: event.target.value || null })}
          >
            <option value="">None: the transition states have the same atoms</option>
            {selectivity.reference_id && !referenceKnown && (
              <option value={selectivity.reference_id}>A node no longer on the canvas</option>
            )}
            {canvas.nodes.length > 0 && (
              <optgroup label="Nodes">
                {canvas.nodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    {placed(canvas, n.id, nodeName(n))}
                  </option>
                ))}
              </optgroup>
            )}
            {canvas.groups.length > 0 && (
              <optgroup label="Groups">
                {canvas.groups.map((g) => (
                  <option key={g.id} value={g.id}>
                    {placed(canvas, g.id, g.label || 'Group')}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </label>
        <p className="muted small">
          With a reference, each transition state gets the free species along its route from it, as its node card
          does, so transition states with different atoms can be compared.
        </p>
        <p className="muted small">
          Leave the temperature empty to use the G_qh temperature in Settings. G_qh is recomputed at this temperature
          from the stored frequencies; E, H and G are used as read from the files.
        </p>
      </section>
      <section aria-label="Outcomes">
        <div className="section-head">
          <h3>Outcomes</h3>
          <button onClick={() => saveOutcomes([...outcomes, { name: freeName(), members: [], experimental: null }])}>
            Add outcome
          </button>
        </div>
        {outcomes.length === 0 ? (
          <p className="muted">No outcomes yet. Add one for each product, such as R and S.</p>
        ) : (
          <table className="members outcomes">
            <thead>
              <tr>
                <th>Outcome</th>
                <th>Transition states</th>
                <th title="Any scale, such as 95 and 5, or 19 and 1">Experiment</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {outcomes.map((outcome, index) => (
                <OutcomeRow
                  key={index}
                  outcome={outcome}
                  canvas={canvas}
                  onChange={(next) => saveOutcomes(outcomes.map((o, i) => (i === index ? next : o)))}
                  onRemove={() => saveOutcomes(outcomes.filter((_, i) => i !== index))}
                />
              ))}
            </tbody>
          </table>
        )}
        <p className="muted small">
          A group counts with all its members except rejected, failed or superseded ones; a TS imported twice counts once. Experimental amounts are optional, on any scale (95 and 5, or 19 and 1).
        </p>
      </section>
      {error && <p role="alert">{error}</p>}
      {result && <ResultView result={result} settings={settings} onSelectNode={onSelectNode} />}
      <Notes key={selectivity.id} record={selectivity.id} notes={selectivity.notes} onSave={(notes) => save({ notes })} />
      {deleting && (
        <ConfirmDialog
          title="Delete selectivity"
          action={() => api.deleteSelectivity(selectivity.id)}
          onDone={() => {
            setDeleting(false)
            onDeleted()
          }}
          onClose={() => setDeleting(false)}
        >
          <p>
            Delete “{selectivity.name}”? The transition states and their calculations are kept. This cannot be undone.
          </p>
        </ConfirmDialog>
      )}
    </div>
  )
}

// oxlint-disable-next-line complexity
function TurnoverResultView({
  turnover,
  result,
  canvas,
  settings,
  onSelectNode,
}: {
  turnover: Turnover
  result: TurnoverResult
  canvas: Canvas
  settings: Settings | null
  onSelectNode: (id: string) => void
}) {
  const unit = settings?.energy_unit ?? 'kcal/mol'
  const svgRef = useRef<SVGSVGElement>(null)
  const dark = useTheme() === 'dark' // D185
  const ok = result.status === 'ok'
  const point = (index: number | null) => (index === null ? null : result.points[index])
  const tdts = point(result.tdts)
  const tdi = point(result.tdi)
  const first = result.cycle[0]
  const branchId =
    canvas.nodes.find((n) => n.id === first)?.branch_id ?? canvas.groups.find((g) => g.id === first)?.outgoing_branch_id
  const colour = canvas.branches.find((b) => b.id === branchId)?.colour ?? '#2459c6'
  const marks = new Map<string, string>()
  if (result.tdts !== null) marks.set(`0:${result.tdts}`, 'TDTS')
  if (result.tdi !== null) marks.set(`0:${result.tdi}`, 'TDI')
  const comparison = result.comparison
  const typeName = energyTypeName(result.energy_type, result.temperature, result.cutoff, result.standard_state, result.job_temperatures)
  return (
    <section aria-label="Turnover result">
      <h3>Result</h3>
      {result.level_label && (
        <p className="muted small">
          {result.level_label} · {typeName} · {result.temperature} K
          {result.temperature_from_settings ? ' (this investigation’s G_qh temperature, in Settings)' : ''}
        </p>
      )}
      {ok ? (
        <>
          <p className="headline" aria-label="TOF">
            <strong>
              TOF = {scientific(result.tof)} s⁻¹
            </strong>{' '}
            <span className="muted">({scientific(result.tof !== null ? result.tof * 3600 : null)} h⁻¹)</span>
          </p>
          <p aria-label="Energetic span">
            δE = {formatDelta(result.span, settings)} {unit} · TDTS{' '}
            <button className="link" onClick={() => tdts && onSelectNode(tdts.id)}>
              {tdts?.label}
            </button>{' '}
            · TDI{' '}
            <button className="link" onClick={() => tdi && onSelectNode(tdi.id)}>
              {tdi?.label}
            </button>{' '}
            · Δ{result.energy_type}
            <sub>r</sub> = {formatDelta(result.reaction, settings)} {unit}
          </p>
          <p className="muted small">
            From δE alone, (k<sub>B</sub>T/h)·e<sup>−δE/RT</sup> = {scientific(result.tof_span)} s⁻¹.
          </p>
        </>
      ) : (
        <p className="notice" role="status">
          {result.status === 'n/a' ? 'n/a: ' : ''}
          {result.message}
        </p>
      )}
      {comparison && (
        <p aria-label="Comparison">
          {comparison.ratio !== null && comparison.percent !== null ? (
            <>
              Compared with “{comparison.name}”: {turnover.name} : {comparison.name} ={' '}
              {comparison.percent.toFixed(1)} : {(100 - comparison.percent).toFixed(1)} (TOF ratio{' '}
              {scientific(comparison.ratio)}), ΔΔG‡<sub>eff</sub> = {formatDelta(comparison.ddg, settings)} {unit}
            </>
          ) : (
            <span className="muted">{comparison.message}</span>
          )}
        </p>
      )}
      {result.profile && (
        <div className="turnover-chart">
          <ProfileChart
            data={result.profile}
            colours={[colour]}
            names={[turnover.name]}
            settings={settings}
            svgRef={svgRef}
            marks={marks}
            dark={dark}
          />
        </div>
      )}
      {result.table && (
        <>
          <div className="section-head">
            <h3>Degree of TOF control</h3>
            <button
              className="small"
              onClick={() => download(investigationUrl(`/api/turnovers/${turnover.id}/table.csv`), 'turnover.csv')}
            >
              Export CSV
            </button>
          </div>
          <table className="energy-table" aria-label="Degree of TOF control">
            <thead>
              <tr>
                {result.table.columns.map((c) => (
                  <th key={c}>{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {result.table.rows.map((row, i) => (
                <tr key={i} className={row[7] ? 'determining' : undefined}>
                  {row.map((cell, j) => (
                    <td key={j} className={j >= 5 && j <= 6 ? 'num' : undefined}>
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {result.notes.length > 0 && (
        <ul className="warnings" aria-label="Result notes">
          {result.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
    </section>
  )
}

function TurnoverEditor({
  turnover,
  turnovers,
  canvas,
  settings,
  energyOptions,
  refreshKey,
  onSaved,
  onDeleted,
  onSelectNode,
}: {
  turnover: Turnover
  turnovers: Turnover[]
  canvas: Canvas
  settings: Settings | null
  energyOptions: EnergyOptions | null
  refreshKey: number
  onSaved: (turnover: Turnover) => void
  onDeleted: () => void
  onSelectNode: (id: string) => void
}) {
  const [result, setResult] = useState<TurnoverResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  useEffect(() => {
    let current = true
    api.turnoverResult(turnover.id).then(
      (found) => current && setResult(found),
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [turnover, refreshKey])

  const save = (fields: TurnoverFields) =>
    api.updateTurnover(turnover.id, fields).then(
      (saved) => {
        setError(null)
        onSaved(saved)
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )

  const takeBranch = (branchId: string) => {
    const branch = canvas.branches.find((b) => b.id === branchId)
    api.branchPathway(branchId).then(
      (found) => {
        if (found.closed) void save({ path: found.path })
        else
          setError(
            `The pathway of “${branch?.name || 'Unnamed branch'}” does not close a cycle here. Close it in the energy drawer and use “Turnover” on it there.`,
          )
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  const names = new Map<string, string>([
    ...canvas.nodes.map((n) => [n.id, nodeName(n)] as [string, string]),
    ...canvas.groups.map((g) => [g.id, `${g.label || 'Group'} (group)`] as [string, string]),
  ])
  const level = energyOptions?.levels.find((l) => l.key === turnover.level)
  const types = level?.types.length
    ? ENERGY_TYPES.filter((t) => level.types.includes(t) || t === turnover.energy_type)
    : ENERGY_TYPES
  const others = turnovers.filter((t) => t.id !== turnover.id)

  return (
    <div className="inspector" aria-label="Turnover">
      <div className="inspector-head">
        <h2>{turnover.name}</h2>
        <button className="danger" onClick={() => setDeleting(true)}>
          Delete…
        </button>
      </div>
      <section aria-label="Cycle">
        <h3>Cycle</h3>
        {turnover.path.length ? (
          <p className="pathway-nodes" aria-label="Pathway">
            {turnover.path.map((id, i) => (
              <span key={i}>
                {i > 0 && ' → '}
                <button className="link" onClick={() => onSelectNode(id)}>
                  {names.get(id) ?? 'a deleted node'}
                </button>
                {i === turnover.path.length - 1 && closesCycle(turnover.path) && (
                  <span className="cycle-mark" title="Cycle closed">
                    {' '}
                    ↻
                  </span>
                )}
              </span>
            ))}
          </p>
        ) : (
          <p className="muted">No pathway yet.</p>
        )}
        <select aria-label="Take a branch's pathway" value="" onChange={(event) => takeBranch(event.target.value)}>
          <option value="" disabled>
            Take a branch’s pathway…
          </option>
          {canvas.branches.map((b) => (
            <option key={b.id} value={b.id}>
              {b.name || 'Unnamed branch'}
            </option>
          ))}
        </select>
        <p className="muted small">
          A cycle is a pathway that returns to an earlier node (↻). Build one in the energy drawer and choose “Turnover”
          on it, or take a branch’s pathway when it closes. Points before the node it returns to are left out.
        </p>
      </section>
      <section className="fields" aria-label="Turnover settings">
        <TextField key={turnover.id} label="Name" value={turnover.name} onCommit={(name) => save({ name })} />
        <div className="field-pair">
          <label className="field">
            <span>Level of theory</span>
            <select
              aria-label="Turnover level"
              value={turnover.level ?? ''}
              onChange={(event) => save({ level: event.target.value || null })}
            >
              {!level && <option value="">{turnover.level ? 'A level no longer listed' : 'Choose…'}</option>}
              {energyOptions?.levels.map((l) => (
                <option key={l.key} value={l.key}>
                  {l.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Energy</span>
            <select
              aria-label="Turnover energy type"
              value={turnover.energy_type}
              onChange={(event) => save({ energy_type: event.target.value as EnergyType })}
            >
              {types.map((t) => (
                <option key={t} value={t}>
                  {energyTypeName(t, result?.temperature, result?.cutoff, result?.standard_state, result?.job_temperatures)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="field-pair">
          <label className="field">
            <span>Temperature (K)</span>
            <NumberInput
              key={String(turnover.temperature)}
              label="Turnover temperature"
              value={turnover.temperature}
              positive
              placeholder={`${settings?.qh_temperature ?? 298.15} (investigation)`}
              onCommit={(temperature) => save({ temperature })}
            />
          </label>
          <label className="field">
            <span>Compare with</span>
            <select
              aria-label="Compare with"
              value={turnover.compare_id ?? ''}
              onChange={(event) => save({ compare_id: event.target.value || null })}
            >
              <option value="">No other cycle</option>
              {others.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
        </div>
        <p className="muted small">
          Leave the temperature empty to use the G_qh temperature in Settings. Each point is relative to the cycle’s
          first node, with the free species that join and leave along the way, so the closing point is the reaction
          energy.
        </p>
      </section>
      {error && <p role="alert">{error}</p>}
      {result && (
        <TurnoverResultView
          turnover={turnover}
          result={result}
          canvas={canvas}
          settings={settings}
          onSelectNode={onSelectNode}
        />
      )}
      <Notes key={turnover.id} record={turnover.id} notes={turnover.notes} onSave={(notes) => save({ notes })} />
      {deleting && (
        <ConfirmDialog
          title="Delete turnover"
          action={() => api.deleteTurnover(turnover.id)}
          onDone={() => {
            setDeleting(false)
            onDeleted()
          }}
          onClose={() => setDeleting(false)}
        >
          <p>
            Delete “{turnover.name}”? The nodes and their calculations are kept. This cannot be undone.
          </p>
        </ConfirmDialog>
      )}
    </div>
  )
}

/** D343: the sets of values papers report, in the Analyses view's list. */
function ReportedList({
  sets,
  shown,
  onChoose,
}: {
  sets: ReportedSet[]
  shown: string | undefined
  onChoose: (setId: string) => void
}) {
  return (
    <div className="outline-section">
      <div className="section-head">
        <h3>Reported by papers</h3>
      </div>
      {sets.length === 0 && (
        <p className="muted small">
          Energies a paper reports, beside your own. “Build mechanism from a paper…” records them.
        </p>
      )}
      <ul className="plain reported-sets" aria-label="Reported by papers">
        {sets.map((set) => (
          <li key={set.set_id}>
            <button className="link" aria-current={shown === set.set_id} onClick={() => onChoose(set.set_id)}>
              {set.citation}
            </button>
            <span className="muted small">
              {set.quantity}, {set.level} · {set.entries.length} {set.entries.length === 1 ? 'value' : 'values'}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** S7: the saved analyses of the investigation. */
// oxlint-disable-next-line complexity
export function AnalysesView({
  canvas,
  settings,
  energyOptions,
  defaultLevel,
  refreshKey,
  openId,
  onSelectNode,
  onChanged,
  onOpenProfile,
  asked,
}: {
  canvas: Canvas
  settings: Settings | null
  energyOptions: EnergyOptions | null
  /** The energy view's level, for a new selectivity or turnover. */
  defaultLevel: string | null
  refreshKey: number
  /** A selectivity or turnover to show first, such as one just created from a selection or a
   * pathway; the parent remounts the view (key) when it changes. */
  openId: string | null
  onSelectNode: (id: string) => void
  /** A change that belongs in the history. */
  onChanged: () => void
  /** D190: open a saved energy profile in the drawer below the canvas. */
  onOpenProfile?: (id: string) => void
  /** D184: New selectivity, turnover or conformer equilibrium from the palette. */
  asked?: Request | null
}) {
  const [list, setList] = useState<Selectivity[] | null>(null)
  const [profiles, setProfiles] = useState<EnergyProfile[] | null>(null)
  const [turnovers, setTurnovers] = useState<Turnover[] | null>(null)
  const [equilibria, setEquilibria] = useState<Equilibrium[] | null>(null)
  const [reported, setReported] = useState<ReportedSet[]>([])
  const [chosen, setChosen] = useState<string | null>(openId)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(
    () =>
      Promise.all([api.selectivities(), api.turnovers(), api.equilibria(), api.reportedSets()]).then(
        ([selectivities, cycles, sets, papers]) => {
          setReported(papers)
          setList(selectivities)
          setTurnovers(cycles)
          setEquilibria(sets)
        },
        (err: unknown) => setError(errorText(err)),
      ),
    [],
  )
  useEffect(() => {
    load()
  }, [load, refreshKey])
  useEffect(() => {
    api.energyProfiles().then(setProfiles, () => setProfiles([]))
  }, [refreshKey])

  // D205: a profile's reference by name.
  const labelOf = (id: string) =>
    canvas.nodes.find((n) => n.id === id)?.label ?? canvas.groups.find((g) => g.id === id)?.label

  const freeName = (taken: Set<string>, base: string, start: number) => {
    let n = start
    while (taken.has(`${base} ${n}`)) n++
    return `${base} ${n}`
  }

  const create = () => {
    const name = freeName(new Set((list ?? []).map((s) => s.name)), 'Selectivity', (list?.length ?? 0) + 1)
    api
      .createSelectivity({
        name,
        level: defaultLevel,
        outcomes: [
          { name: 'Outcome 1', members: [], experimental: null },
          { name: 'Outcome 2', members: [], experimental: null },
        ],
      })
      .then(
        (created) => {
          setList((current) => [...(current ?? []), created])
          setChosen(created.id)
          onChanged()
        },
        (err: unknown) => setError(errorText(err)),
      )
  }

  const createTurnover = () => {
    const name = freeName(new Set((turnovers ?? []).map((t) => t.name)), 'Turnover', (turnovers?.length ?? 0) + 1)
    api.createTurnover({ name, level: defaultLevel }).then(
      (created) => {
        setTurnovers((current) => [...(current ?? []), created])
        setChosen(created.id)
        onChanged()
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  const createEquilibrium = () => {
    const name = freeName(
      new Set((equilibria ?? []).map((e) => e.name)),
      'Conformer equilibrium',
      (equilibria?.length ?? 0) + 1,
    )
    api.createEquilibrium({ name, level: defaultLevel }).then(
      (created) => {
        setEquilibria((current) => [...(current ?? []), created])
        setChosen(created.id)
        onChanged()
      },
      (err: unknown) => setError(errorText(err)),
    )
  }

  // Names are numbered after those that exist, so a new one waits until they are loaded.
  const ready = list !== null && turnovers !== null && equilibria !== null
  useRequest(asked, ready ? 'analyses' : null, (action) => {
    if (action === 'new-selectivity') create()
    else if (action === 'new-turnover') createTurnover()
    else if (action === 'new-equilibrium') createEquilibrium()
  })

  const shownReported = reported.find((s) => s.set_id === chosen) ?? null
  const shownEquilibrium = equilibria?.find((e) => e.id === chosen) ?? null
  const shownTurnover = shownEquilibrium ? null : (turnovers?.find((t) => t.id === chosen) ?? null)
  const shown =
    shownReported || shownTurnover || shownEquilibrium
      ? null
      : (list?.find((s) => s.id === chosen) ?? list?.[0] ?? null)
  const fallbackTurnover =
    shownReported || shown || shownTurnover || shownEquilibrium ? null : (turnovers?.[0] ?? null)
  const turnover = shownTurnover ?? fallbackTurnover
  const equilibrium =
    shownEquilibrium ?? (shownReported || shown || turnover ? null : (equilibria?.[0] ?? null))
  // With no analysis of the user's own, a paper's values are what there is to see.
  const comparison = shownReported ?? (shown || turnover || equilibrium ? null : (reported[0] ?? null))
  const loaded = list !== null && turnovers !== null && equilibria !== null
  return (
    <div className="workspace analyses">
      <nav className="outline" aria-label="Analyses">
        <div className="outline-section">
          <div className="section-head">
            <h3>Selectivity</h3>
            <button className="small" onClick={create} aria-label="New selectivity">
              New
            </button>
          </div>
          {list && list.length === 0 && (
            <p className="muted small">
              ΔΔG‡ and the predicted ratio from competing transition states. Select the TSs or groups on the canvas and
              choose “Selectivity…”, or start a new one here.
            </p>
          )}
          <ul className="plain">
            {list?.map((s) => (
              <li key={s.id}>
                <button className="link" aria-current={shown?.id === s.id} onClick={() => setChosen(s.id)}>
                  {s.name}
                </button>
              </li>
            ))}
          </ul>
        </div>
        <div className="outline-section">
          <div className="section-head">
            <h3>Turnover</h3>
            <button className="small" onClick={createTurnover} aria-label="New turnover">
              New
            </button>
          </div>
          {turnovers && turnovers.length === 0 && (
            <p className="muted small">
              The TOF of a closed catalytic cycle and the states that determine it (energetic span). Close a pathway in
              the energy drawer and choose “Turnover”, or start a new one here.
            </p>
          )}
          <ul className="plain">
            {turnovers?.map((t) => (
              <li key={t.id}>
                <button className="link" aria-current={turnover?.id === t.id} onClick={() => setChosen(t.id)}>
                  {t.name}
                </button>
              </li>
            ))}
          </ul>
        </div>
        <div className="outline-section">
          <div className="section-head">
            <h3>Conformer equilibrium</h3>
            <button className="small" onClick={createEquilibrium} aria-label="New conformer equilibrium">
              New
            </button>
          </div>
          {equilibria && equilibria.length === 0 && (
            <p className="muted small">
              Populations of conformers, the rates of the TSs between them and the time to reach equilibrium. Select
              the conformers and TSs on the canvas and choose “Conformer equilibrium…”, or start a new one here.
            </p>
          )}
          <ul className="plain">
            {equilibria?.map((e) => (
              <li key={e.id}>
                <button className="link" aria-current={equilibrium?.id === e.id} onClick={() => setChosen(e.id)}>
                  {e.name}
                </button>
              </li>
            ))}
          </ul>
        </div>
        <ReportedList sets={reported} shown={comparison?.set_id} onChoose={setChosen} />
        <div className="outline-section">
          <div className="section-head">
            <h3>Energy profiles</h3>
          </div>
          {profiles && profiles.length === 0 && (
            <p className="muted small">
              Figures of pathways, saved as you build them in “Profile and table” below the canvas.
            </p>
          )}
          <ul className="plain" aria-label="Energy profiles">
            {profiles?.map((p) => {
              const shown = p.paths.filter((path) => path.shown).length
              return (
                <li key={p.id}>
                  <button
                    className="link"
                    onClick={() => onOpenProfile?.(p.id)}
                    title="Open in the drawer below the canvas (D190)"
                  >
                    {p.name}
                  </button>{' '}
                  <span className="muted small">
                    {shown} of {p.paths.length} {p.paths.length === 1 ? 'pathway' : 'pathways'} shown
                    {p.reference_id && labelOf(p.reference_id) ? ` · relative to ${labelOf(p.reference_id)}` : ''}
                  </span>
                </li>
              )
            })}
          </ul>
        </div>
        {error && <p role="alert">{error}</p>}
      </nav>
      <main className="main">
        {comparison ? (
          <ReportedComparisonView
            key={comparison.set_id}
            set={comparison}
            energyOptions={energyOptions}
            refreshKey={refreshKey}
            onSelectNode={onSelectNode}
            onRemoved={() => {
              setChosen(null)
              load()
              onChanged()
            }}
          />
        ) : shown ? (
          <SelectivityEditor
            key={shown.id}
            selectivity={shown}
            canvas={canvas}
            settings={settings}
            energyOptions={energyOptions}
            refreshKey={refreshKey}
            onSaved={(saved) => {
              setList((current) => (current ?? []).map((s) => (s.id === saved.id ? saved : s)))
              onChanged()
            }}
            onDeleted={() => {
              setList((current) => (current ?? []).filter((s) => s.id !== shown.id))
              setChosen(null)
              onChanged()
            }}
            onSelectNode={onSelectNode}
          />
        ) : turnover ? (
          <TurnoverEditor
            key={turnover.id}
            turnover={turnover}
            turnovers={turnovers ?? []}
            canvas={canvas}
            settings={settings}
            energyOptions={energyOptions}
            refreshKey={refreshKey}
            onSaved={(saved) => {
              setTurnovers((current) => (current ?? []).map((t) => (t.id === saved.id ? saved : t)))
              onChanged()
            }}
            onDeleted={() => {
              // Deleting a turnover clears comparisons with it (D86).
              setChosen(null)
              load()
              onChanged()
            }}
            onSelectNode={onSelectNode}
          />
        ) : equilibrium ? (
          <EquilibriumEditor
            key={equilibrium.id}
            equilibrium={equilibrium}
            canvas={canvas}
            settings={settings}
            energyOptions={energyOptions}
            refreshKey={refreshKey}
            onSaved={(saved) => {
              setEquilibria((current) => (current ?? []).map((e) => (e.id === saved.id ? saved : e)))
              onChanged()
            }}
            onDeleted={() => {
              setEquilibria((current) => (current ?? []).filter((e) => e.id !== equilibrium.id))
              setChosen(null)
              onChanged()
            }}
            onSelectNode={onSelectNode}
          />
        ) : (
          loaded && (
            <EmptyState
              icon="chart"
              title="No analyses yet"
              actions={
                <>
                  <button className="primary" onClick={create}>
                    <Icon name="plus" />
                    New selectivity
                  </button>
                  <button onClick={createTurnover}>
                    <Icon name="plus" />
                    New turnover
                  </button>
                  <button onClick={createEquilibrium}>
                    <Icon name="plus" />
                    New conformer equilibrium
                  </button>
                </>
              }
              tip={
                <>
                  Tip: select the competing TSs or groups on the canvas and choose “Selectivity…” in the side
                  panel or their right-click menu to start with one outcome for each. <kbd>{PALETTE_KEY}</kbd> finds
                  every command.
                </>
              }
            >
              Analyses compare competing transition states (selectivity, ΔΔG‡ and predicted ratios), give the
              turnover frequency of a closed catalytic cycle (energetic span) or the populations of conformers. Each
              one is saved with the investigation and follows its energies.
            </EmptyState>
          )
        )}
      </main>
    </div>
  )
}
