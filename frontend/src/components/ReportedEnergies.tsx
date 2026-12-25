/** D343, FR-PANEL-18: the energies papers report, on the node panel and beside the user's own in
 * the Analyses view. They are the paper's, never an energy of the app. */
import { useEffect, useState } from 'react'
import {
  api,
  energyTypeName,
  type EnergyOptions,
  type EnergyType,
  type Node,
  type ReportedComparison,
  type ReportedSet,
  type ReportedValue,
} from '../api'
import { minus } from '../cardEnergy'
import { checkText, needsLook, printedText } from '../reported'
import { downloadBlob, errorText } from '../util'
import { ConfirmDialog } from './ConfirmDialog'

function DoiLink({ doi }: { doi: string }) {
  return (
    <a href={`https://doi.org/${encodeURI(doi)}`} target="_blank" rel="noreferrer">
      {doi}
    </a>
  )
}

/** Where the number stands: file, page and place, as far as they were said. */
function source(entry: ReportedValue): string {
  return [entry.file, entry.page !== null && `page ${entry.page}`, entry.place].filter(Boolean).join(', ')
}

/** The person's correction of one value: its printed number (empty: not read) and note. */
function CorrectionForm({ node, entry, onDone }: { node: Node; entry: ReportedValue; onDone: () => void }) {
  const [printed, setPrinted] = useState(entry.printed ?? '')
  const [note, setNote] = useState(entry.note)
  const [error, setError] = useState<string | null>(null)
  const save = (event: React.FormEvent) => {
    event.preventDefault()
    api
      .correctReported(node.id, entry.id, { printed: printed.trim() || null, note })
      .then(onDone, (err: unknown) => setError(errorText(err)))
  }
  return (
    <form className="reported-form" onSubmit={save}>
      <label className="field">
        <span>Number as printed ({entry.unit}); empty: not read</span>
        <input aria-label="Printed number" autoFocus value={printed} onChange={(event) => setPrinted(event.target.value)} />
      </label>
      <label className="field">
        <span>Note</span>
        <input aria-label="Note on the value" value={note} onChange={(event) => setNote(event.target.value)} />
      </label>
      <div className="buttons">
        <button type="submit" className="primary small">
          Save
        </button>
        <button type="button" className="small" onClick={onDone}>
          Cancel
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  )
}

function Facts({ entry }: { entry: ReportedValue }) {
  const facts = [
    ['Level', entry.level],
    ['Conditions', entry.conditions],
    ['Zero', entry.is_zero ? 'this species' : entry.zero],
    ['From', source(entry)],
    ['Note', entry.note],
  ].filter(([, text]) => text)
  return (
    <dl className="reported-facts">
      {facts.map(([term, text]) => (
        <div key={term}>
          <dt>{term}</dt>
          <dd>{text}</dd>
        </div>
      ))}
    </dl>
  )
}

function Entry({ node, entry, onChanged }: { node: Node; entry: ReportedValue; onChanged?: () => void }) {
  const [correcting, setCorrecting] = useState(false)
  const [removing, setRemoving] = useState(false)
  return (
    <li className="reported-entry">
      <div className="reported-value">
        <strong>{minus(printedText(entry))}</strong>
        <span>
          {entry.quantity} of “{entry.name}”
        </span>
      </div>
      <div>
        {entry.citation}
        {entry.doi && (
          <>
            {' · '}
            <DoiLink doi={entry.doi} />
          </>
        )}
      </div>
      <Facts entry={entry} />
      <div className={needsLook(entry.check) ? 'reported-check look' : 'reported-check'}>
        {checkText(entry.check, entry.note)}
      </div>
      {onChanged && !correcting && (
        <div className="buttons">
          <button className="small" onClick={() => setCorrecting(true)}>
            Correct…
          </button>
          <button className="small quiet" onClick={() => setRemoving(true)}>
            Remove
          </button>
        </div>
      )}
      {onChanged && correcting && (
        <CorrectionForm
          node={node}
          entry={entry}
          onDone={() => {
            setCorrecting(false)
            onChanged()
          }}
        />
      )}
      {removing && (
        <ConfirmDialog
          title="Remove reported value"
          confirm="Remove"
          action={() => api.removeReported(node.id, entry.id)}
          onDone={() => {
            setRemoving(false)
            onChanged?.()
          }}
          onClose={() => setRemoving(false)}
        >
          <p>
            Remove {entry.quantity} of “{entry.name}” ({entry.citation}) from this node?
          </p>
        </ConfirmDialog>
      )}
    </li>
  )
}

/** The node panel's section; nothing without a reported value. Without `onChanged` (the
 * read-only copy) nothing can be corrected or removed. */
export function ReportedSection({ node, onChanged }: { node: Node; onChanged?: () => void }) {
  if (!node.reported?.length) return null
  return (
    <section aria-label="Reported in papers">
      <h3>Reported in papers</h3>
      <p className="muted small">The values are the papers', not energies of this investigation.</p>
      <ul className="plain reported-list">
        {node.reported.map((entry) => (
          <Entry key={entry.id} node={node} entry={entry} onChanged={onChanged} />
        ))}
      </ul>
    </section>
  )
}

/** A check as a small mark, its words in the tooltip. */
function Mark({ words, look }: { words: string; look: boolean }) {
  return (
    <span className={look ? 'reported-mark look' : 'reported-mark'} role="img" aria-label={words} title={words}>
      {look ? '⚠' : '✓'}
    </span>
  )
}

function PaperCell({ row, unit }: { row: ReportedComparison['rows'][number]; unit: string }) {
  const { value, printed, check, note } = row.reported
  const other = printed !== null && row.reported.unit !== unit
  return (
    <td className="num">
      {value === null ? (
        <span className="muted">not read</span>
      ) : (
        minus(other ? value.toFixed(1) : printed!)
      )}
      {other && (
        <span className="muted small">
          {' '}
          ({minus(printed)} {row.reported.unit})
        </span>
      )}
      <Mark words={checkText(check, note)} look={needsLook(check)} />
    </td>
  )
}

function OwnCell({ row }: { row: ReportedComparison['rows'][number] }) {
  if (row.own === null)
    return <td className="reported-none">{row.own_message ?? '—'}</td>
  return (
    <td className="num">
      {minus(row.own.toFixed(1))}
      {row.own_check ? <Mark words={row.own_check} look /> : <span className="reported-mark" />}
    </td>
  )
}

function ComparisonTable({ found, onSelectNode }: { found: ReportedComparison; onSelectNode: (id: string) => void }) {
  const own = found.own_level?.label ?? 'no level'
  return (
    <table className="energy-table reported-table" aria-label="Reported and own energies">
      <thead>
        <tr>
          <th>Species</th>
          <th>Node</th>
          <th className="level-head">
            Paper ({found.unit})<span>{`${found.quantity}, ${found.paper_level}`}</span>
          </th>
          <th className="level-head">
            Yours ({found.unit})<span>{`${energyTypeName(found.own_type)}, ${own}`}</span>
            {found.zero_node && <span>relative to {found.zero_node.label || 'Untitled node'}</span>}
          </th>
        </tr>
      </thead>
      <tbody>
        {found.rows.map((row) => (
          <tr key={row.entry_id}>
            <td>{row.name}</td>
            <td>
              <button className="link" onClick={() => onSelectNode(row.node_id)}>
                {row.node_label || 'Untitled node'}
              </button>
            </td>
            <PaperCell row={row} unit={found.unit} />
            <OwnCell row={row} />
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** The level and energy type of the user's own column. */
function OwnChoice({
  found,
  options,
  onLevel,
  onType,
}: {
  found: ReportedComparison
  options: EnergyOptions | null
  onLevel: (level: string) => void
  onType: (type: EnergyType) => void
}) {
  const types = options?.levels.find((level) => level.key === found.own_level?.key)?.types ?? [found.own_type]
  return (
    <div className="field-pair">
      <label className="field">
        <span>Your level of theory</span>
        <select aria-label="Comparison level" value={found.own_level?.key ?? ''} onChange={(event) => onLevel(event.target.value)}>
          {options?.levels.map((level) => (
            <option key={level.key} value={level.key}>
              {level.label}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>Your energy</span>
        <select
          aria-label="Comparison energy type"
          value={found.own_type}
          onChange={(event) => onType(event.target.value as EnergyType)}
        >
          {types.map((type) => (
            <option key={type} value={type}>
              {energyTypeName(type)}
            </option>
          ))}
        </select>
      </label>
    </div>
  )
}

/** One set of a paper's values beside the user's own at one level (D343e): never their
 * difference. */
export function ReportedComparisonView({
  set,
  energyOptions,
  refreshKey,
  onSelectNode,
  onRemoved,
}: {
  set: ReportedSet
  energyOptions: EnergyOptions | null
  refreshKey: number
  onSelectNode: (id: string) => void
  onRemoved: () => void
}) {
  const [level, setLevel] = useState<string | null>(null)
  const [type, setType] = useState<EnergyType | null>(null)
  const [found, setFound] = useState<ReportedComparison | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [removing, setRemoving] = useState(false)

  useEffect(() => {
    let current = true
    api.compareReported(set.set_id, level, type).then(
      (result) => {
        if (!current) return
        setFound(result)
        setError(null)
      },
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [set, level, type, refreshKey])

  const exportCsv = () =>
    api.reportedCsv(set.set_id, level, type).then(
      (blob) => downloadBlob(blob, 'reported-energies.csv'),
      (err: unknown) => setError(errorText(err)),
    )

  return (
    <div className="inspector reported-compare" aria-label="Reported by papers">
      <div className="section-head">
        <h2>{set.citation}</h2>
        <button className="small danger" onClick={() => setRemoving(true)}>
          Remove these values…
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {found && (
        <>
          <p className="muted small">
            {[found.paper_conditions, found.paper_zero && `The paper's zero: ${found.paper_zero}`]
              .filter(Boolean)
              .join(' · ')}
          </p>
          <OwnChoice found={found} options={energyOptions} onLevel={setLevel} onType={setType} />
          <p className="reported-warning">
            The two columns are at different levels of theory, so compare the pattern, not single numbers.
          </p>
          {found.notes.length > 0 && (
            <ul className="reported-notes" aria-label="Notes on the comparison">
              {found.notes.map((note) => (
                <li key={note.message}>{note.message}</li>
              ))}
            </ul>
          )}
          <div className="section-head">
            <h3>Energies</h3>
            <button className="small" onClick={() => void exportCsv()}>
              Export CSV
            </button>
          </div>
          <div className="reported-scroll">
            <ComparisonTable found={found} onSelectNode={onSelectNode} />
          </div>
        </>
      )}
      {removing && (
        <ConfirmDialog
          title="Remove reported values"
          confirm="Remove"
          action={() => api.removeReportedSet(set.set_id)}
          onDone={() => {
            setRemoving(false)
            onRemoved()
          }}
          onClose={() => setRemoving(false)}
        >
          <p>
            Remove the {set.entries.length} values of “{set.citation}” ({set.quantity}) from their nodes? The nodes and
            your own energies are kept.
          </p>
        </ConfirmDialog>
      )}
    </div>
  )
}
