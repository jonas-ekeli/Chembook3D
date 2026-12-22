import { useEffect, useRef, useState, type Ref } from 'react'
import {
  api,
  formatDelta,
  SIDES,
  speciesChip,
  STATUSES,
  type Branch,
  type Canvas,
  type EnergyView,
  type Group,
  type GroupDeletePreview,
  type LocalJob,
  type Node,
  type NodeDeletePreview,
  type Settings,
  type Side,
  type SpeciesDirection,
  type Status,
  type Transition,
} from '../api'
import { Modal } from './Modal'
import { Notes, TextField } from './Fields'
import { useSent } from '../drafts'
import { AtomMatchDialog } from './AtomMatchDialog'
import { ScanPathDialog } from './ScanPathDialog'
import { TsGuessDialog } from './TsGuessDialog'
import { ScanPathsSection } from './ScanPathsOnEdge'
import { MAX_OVERLAY, OverlayDialog } from './OverlayDialog'
import { CompareStericsDialog } from './Sterics'
import { useRequest, type Request } from '../commands'
import { groupActions, scanPathEnds, selectionActions, singlePointNodes } from '../panelActions'
import { memberShare, populationSummary } from '../populations'
import { errorText } from '../util'

const nodeName = (n: Node | undefined) => (n ? n.label || 'Untitled node' : 'a deleted node')
const branchName = (b: Branch | undefined) => (b ? b.name || 'Unnamed branch' : '—')

function StatusField({ value, onChange }: { value: Status; onChange: (status: Status) => void }) {
  return (
    <label className="field">
      <span>Status</span>
      <select value={value} onChange={(event) => onChange(event.target.value as Status)}>
        {STATUSES.map((s) => (
          <option key={s.value} value={s.value}>
            {s.label}
          </option>
        ))}
      </select>
    </label>
  )
}

/** D76: which side of a box an arrow's end is drawn on. */
function SideField({ label, value, onChange }: { label: string; value: Side; onChange: (side: Side) => void }) {
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value as Side)}>
        {SIDES.map((side) => (
          <option key={side} value={side}>
            {side[0].toUpperCase() + side.slice(1)}
          </option>
        ))}
      </select>
    </label>
  )
}

/** One endpoint of a transition, as a link that selects it. */
function EndLink({
  canvas,
  id,
  onSelectNode,
  onSelectGroup,
}: {
  canvas: Canvas
  id: string
  onSelectNode: (id: string) => void
  onSelectGroup: (id: string) => void
}) {
  const node = canvas.nodes.find((n) => n.id === id)
  if (node) {
    return (
      <button className="link" onClick={() => onSelectNode(id)}>
        {nodeName(node)}
      </button>
    )
  }
  const group = canvas.groups.find((g) => g.id === id)
  return group ? (
    <button className="link" onClick={() => onSelectGroup(id)}>
      {group.label || 'Group'} (group)
    </button>
  ) : (
    <em>deleted</em>
  )
}

/** FR-SPC-03: free species that join or leave on a transition, and W-BALANCE (D69). */
function TransitionSpeciesSection({
  transition,
  canvas,
  onChanged,
  onSelectNode,
  anchor,
}: {
  transition: Transition
  canvas: Canvas
  onChanged: () => void
  onSelectNode: (id: string) => void
  /** D184: where "Free species…" of the edge's menu takes the focus. */
  anchor?: Ref<HTMLElement>
}) {
  const [error, setError] = useState<string | null>(null)
  const available = canvas.species.filter((s) => !transition.species.some((e) => e.species_id === s.id))
  const [speciesId, setSpeciesId] = useState('')
  const [direction, setDirection] = useState<SpeciesDirection>('joins')
  const [count, setCount] = useState(1)
  const chosen = available.some((s) => s.id === speciesId) ? speciesId : (available[0]?.id ?? '')
  const run = (promise: Promise<unknown>) =>
    promise.then(
      () => {
        setError(null)
        onChanged()
      },
      (err: unknown) => setError(errorText(err)),
    )
  return (
    <section aria-label="Free species on this transition" ref={anchor} tabIndex={-1} className="jump-target">
      <h3>Free species</h3>
      {transition.warnings.length > 0 && (
        <ul className="warnings" aria-label="Transition warnings">
          {transition.warnings.map((w, i) => (
            <li key={i}>
              <span className="badge warn">{w.code}</span> {w.message}
            </li>
          ))}
        </ul>
      )}
      {transition.species.length === 0 ? (
        <p className="muted small">
          None. Add a substrate that joins here, or a fragment that leaves, so energies stay balanced.
        </p>
      ) : (
        <ul className="plain species-list" aria-label="Species on this transition">
          {transition.species.map((entry) => (
            <li key={entry.species_id}>
              <button
                className={`chip species-${entry.direction}`}
                title={entry.formula ?? undefined}
                onClick={() => onSelectNode(entry.species_id)}
              >
                {speciesChip(entry)}
              </button>
              <select
                aria-label={`Direction of ${entry.label}`}
                value={entry.direction}
                onChange={(event) =>
                  run(
                    api.attachSpecies(transition.id, entry.species_id, event.target.value as SpeciesDirection, entry.count),
                  )
                }
              >
                <option value="joins">joins</option>
                <option value="leaves">leaves</option>
              </select>
              <input
                key={entry.count}
                type="number"
                min={1}
                aria-label={`Count of ${entry.label}`}
                className="count"
                defaultValue={entry.count}
                onBlur={(event) => {
                  const value = Number(event.target.value)
                  if (Number.isInteger(value) && value >= 1 && value !== entry.count)
                    run(api.attachSpecies(transition.id, entry.species_id, entry.direction, value))
                }}
              />
              <button
                className="small icon danger"
                aria-label={`Remove ${entry.label}`}
                onClick={() => run(api.detachSpecies(transition.id, entry.species_id))}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      {canvas.species.length === 0 ? (
        <p className="muted small">Create one under Free species in the outline first.</p>
      ) : (
        available.length > 0 && (
          <div className="species-add" role="group" aria-label="Add a free species">
            <select aria-label="Species to add" value={chosen} onChange={(event) => setSpeciesId(event.target.value)}>
              {available.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.label || 'Untitled species'}
                  {s.formula ? ` (${s.formula})` : ''}
                </option>
              ))}
            </select>
            <select
              aria-label="Joins or leaves"
              value={direction}
              onChange={(event) => setDirection(event.target.value as SpeciesDirection)}
            >
              <option value="joins">joins</option>
              <option value="leaves">leaves</option>
            </select>
            <input
              type="number"
              min={1}
              className="count"
              aria-label="Count"
              value={count}
              onChange={(event) => setCount(Math.max(1, Math.round(Number(event.target.value) || 1)))}
            />
            <button disabled={!chosen} onClick={() => run(api.attachSpecies(transition.id, chosen, direction, count))}>
              Add
            </button>
          </div>
        )
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  )
}

/** FR-EDGE-01…03: a transition's ends, status and notes; direct connections say "no TS". */
/** D264b: an edge Claude proposed: its confidence and evidence, and the user's Accept, Fix
 * (move one end to another node) and Reject, with Accept all high for the whole canvas. */
function ProposalSection({
  transition,
  canvas,
  onChanged,
  onRejected,
}: {
  transition: Transition
  canvas: Canvas
  onChanged: () => void
  onRejected: () => void
}) {
  const [fixing, setFixing] = useState(false)
  const [end, setEnd] = useState<'source' | 'target'>('target')
  const [to, setTo] = useState('')
  const [error, setError] = useState<string | null>(null)
  if (!transition.review) return null
  const open = transition.review === 'open'
  const confidence = transition.confidence ?? 'low'
  const high = canvas.transitions.filter((t) => t.review === 'open' && t.confidence === 'high').length
  const run = (done: Promise<unknown>, then: () => void) =>
    done.then(then, (err: unknown) => setError(errorText(err)))
  const kept = end === 'source' ? transition.target_id : transition.source_id
  const current = end === 'source' ? transition.source_id : transition.target_id
  const choices = [
    ...canvas.nodes.filter((n) => n.kind !== 'species').map((n) => ({ id: n.id, label: nodeName(n) })),
    ...canvas.groups.map((g) => ({ id: g.id, label: `${g.label || 'Group'} (group)` })),
  ].filter((c) => c.id !== kept && c.id !== current)
  return (
    <section className="proposal-review" aria-label="Proposed by Claude">
      <h3>
        Proposed by Claude{' '}
        <span className={`chip proposal proposal-${confidence}`} title={`${confidence} confidence (A184)`}>
          {confidence}
        </span>{' '}
        <span className="muted small">{open ? 'to review' : 'accepted'}</span>
      </h3>
      <p className="evidence" aria-label="Evidence">
        {transition.evidence || 'No evidence given.'}
      </p>
      {open && (
        <div className="buttons">
          <button className="primary small" onClick={() => run(api.acceptProposal(transition.id), onChanged)}>
            Accept
          </button>
          <button className="small" aria-expanded={fixing} onClick={() => setFixing(!fixing)}>
            Fix…
          </button>
          <button className="danger small" onClick={() => run(api.rejectProposal(transition.id), onRejected)}>
            Reject
          </button>
          {high > 0 && (
            <button className="small" onClick={() => run(api.acceptHighProposals(), onChanged)}>
              Accept all high ({high})
            </button>
          )}
        </div>
      )}
      {open && fixing && (
        <div className="fields" role="group" aria-label="Fix the edge">
          <label className="field">
            <span>End</span>
            <select value={end} onChange={(event) => setEnd(event.target.value as 'source' | 'target')}>
              <option value="source">Start</option>
              <option value="target">End</option>
            </select>
          </label>
          <label className="field">
            <span>Move to</span>
            <select value={to} onChange={(event) => setTo(event.target.value)}>
              <option value="">Choose a node…</option>
              {choices.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
          <div className="buttons">
            <button
              className="small"
              disabled={!to}
              onClick={() =>
                run(api.fixProposal(transition.id, end, to), () => {
                  setFixing(false)
                  setTo('')
                  onChanged()
                })
              }
            >
              Move the {end === 'source' ? 'start' : 'end'}
            </button>
          </div>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  )
}

export function TransitionInspector({
  transition,
  canvas,
  settings,
  refreshKey,
  onChanged,
  onNotice,
  onDeleted,
  onSelectNode,
  onSelectGroup,
  asked,
}: {
  transition: Transition
  canvas: Canvas
  /** The energy unit for the scan paths' tops (D121). */
  settings: Settings | null
  refreshKey: number
  onChanged: () => void
  /** D121: something changed through a scan path, with a notice to show. */
  onNotice: (notice?: string) => void
  onDeleted: () => void
  onSelectNode: (id: string) => void
  onSelectGroup: (id: string) => void
  /** D184: an action asked from a right-click menu, the palette or a key. */
  asked?: Request | null
}) {
  const paths = transition.scan_paths ?? []
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState(false)
  const species = useRef<HTMLElement>(null)
  useRequest(asked, transition.id, (action) => {
    if (action === 'delete') setConfirm(true)
    else if (action === 'species') {
      const section = species.current
      section?.scrollIntoView({ block: 'start', behavior: 'smooth' })
      ;(section?.querySelector<HTMLElement>('select') ?? section)?.focus({ preventScroll: true })
    }
  })
  const update = (fields: Partial<Pick<Transition, 'status' | 'notes' | 'source_side' | 'target_side'>>) =>
    api.updateTransition(transition.id, fields).then(
      () => {
        onChanged()
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )
  const ends = { canvas, onSelectNode, onSelectGroup }
  return (
    <div className="inspector" aria-label="Transition inspector">
      <div className="inspector-head">
        <h2>Transition</h2>
        <span className="spacer" />
        <button className="danger" onClick={() => setConfirm(true)}>
          Delete transition
        </button>
      </div>
      <p className="transition-ends">
        <EndLink id={transition.source_id} {...ends} /> → <EndLink id={transition.target_id} {...ends} />
      </p>
      <div className="facts">
        {transition.direct ? (
          <span className="no-ts" title="Neither end is a transition-state node (D53)">
            Direct connection: no TS
          </span>
        ) : (
          <span>Through a transition-state node</span>
        )}
        {transition.cross_branch && <span>Between branches (interconversion)</span>}
      </div>
      <ProposalSection transition={transition} canvas={canvas} onChanged={onChanged} onRejected={onDeleted} />
      <section className="fields">
        <StatusField value={transition.status} onChange={(status) => update({ status })} />
        <SideField
          label="Arrow leaves from"
          value={transition.source_side}
          onChange={(source_side) => update({ source_side })}
        />
        <SideField
          label="Arrow arrives at"
          value={transition.target_side}
          onChange={(target_side) => update({ target_side })}
        />
      </section>
      <TransitionSpeciesSection
        transition={transition}
        canvas={canvas}
        onChanged={onChanged}
        onSelectNode={onSelectNode}
        anchor={species}
      />
      <ScanPathsSection
        transition={transition}
        canvas={canvas}
        settings={settings}
        refreshKey={refreshKey}
        onChanged={onNotice}
        onSelectNode={onSelectNode}
      />
      <Notes key={transition.id} record={transition.id} notes={transition.notes} onSave={(notes) => update({ notes })} />
      {error && <p role="alert">{error}</p>}
      {confirm && (
        <Modal
          title="Delete transition?"
          onClose={() => setConfirm(false)}
          actions={
            <>
              <button onClick={() => setConfirm(false)}>Cancel</button>
              <button
                className="danger"
                onClick={() => api.deleteTransition(transition.id).then(onDeleted, (err: unknown) => setError(errorText(err)))}
              >
                Delete
              </button>
            </>
          }
        >
          <p>Only this transition is removed; both nodes stay.</p>
          {paths.length > 0 && (
            <>
              <p>These scan paths stay as nodes, unlinked, with their boxes back on the canvas (INV-7):</p>
              <ul aria-label="Scan paths kept">
                {paths.map((p) => (
                  <li key={p.node_id}>{p.label || 'Untitled path'}</li>
                ))}
              </ul>
            </>
          )}
        </Modal>
      )}
    </div>
  )
}

/** FR-BR-01, FR-BR-04: a branch's fields, parents, full lineage, children and nodes. */
export function BranchInspector({
  branch,
  canvas,
  onChanged,
  onDeleted,
  onSelectNode,
  onSelectBranch,
  onArranged,
}: {
  branch: Branch
  canvas: Canvas
  onChanged: () => void
  onDeleted: () => void
  onSelectNode: (id: string) => void
  onSelectBranch: (id: string) => void
  onArranged: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [sterics, setSterics] = useState(false)
  const byId = new Map(canvas.branches.map((b) => [b.id, b]))
  const update = (fields: Parameters<typeof api.updateBranch>[1]) =>
    api.updateBranch(branch.id, fields).then(
      () => {
        onChanged()
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )
  const members = canvas.nodes.filter((n) => n.branch_id === branch.id)
  // Each change builds on the last list sent, not on one loaded before it (D323d).
  const { current: parents, sent, refused } = useSent(branch.parent_ids)
  const setParents = (parent_ids: string[]) => {
    sent(parent_ids)
    void update({ parent_ids }).then((ok) => {
      if (!ok) refused()
    })
  }
  const splitNode = canvas.nodes.find((n) => n.id === branch.split_node_id)
  const startedBy = canvas.groups.find((g) => g.outgoing_branch_id === branch.id)
  const link = (id: string) => (
    <button key={id} className="link" onClick={() => onSelectBranch(id)}>
      {branchName(byId.get(id))}
    </button>
  )

  return (
    <div className="inspector" aria-label="Branch inspector">
      <div className="inspector-head">
        <span className="swatch large" style={{ background: branch.colour }} />
        <h2>{branchName(branch)}</h2>
        <div className="inspector-actions">
          <button onClick={() => api.arrangeBranch(branch.id).then(onArranged, (err: unknown) => setError(errorText(err)))}>
            Arrange branch
          </button>
          <button className="danger" onClick={() => setConfirm(true)}>
            Delete branch
          </button>
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      <section aria-label="Lineage" className="lineage">
        <h3>Lineage</h3>
        {branch.lineage_paths.map((path) => (
          <p key={path.join('-')} className="lineage-path">
            {path.map((id, i) => (
              <span key={id}>
                {i > 0 && ' → '}
                {id === branch.id ? <strong>{branchName(branch)}</strong> : link(id)}
              </span>
            ))}
          </p>
        ))}
        <p className="muted small">
          {branch.child_ids.length ? <>Children: {branch.child_ids.map((id, i) => <span key={id}>{i > 0 && ', '}{link(id)}</span>)}</> : 'No child branches.'}
        </p>
        {splitNode && (
          <p className="muted small">
            Split from{' '}
            <button className="link" onClick={() => onSelectNode(splitNode.id)}>
              {nodeName(splitNode)}
            </button>
          </p>
        )}
        {startedBy && <p className="muted small">Starts at group “{startedBy.label || 'Group'}”.</p>}
      </section>
      <section className="fields" aria-label="Details">
        <TextField key={branch.id} label="Name" value={branch.name} onCommit={(name) => update({ name })} />
        <label className="field">
          <span>Colour</span>
          <input
            type="color"
            aria-label="Colour"
            value={branch.colour}
            onChange={(event) => update({ colour: event.target.value })}
          />
        </label>
        <StatusField value={branch.status} onChange={(status) => update({ status })} />
        <fieldset className="field parents">
          <legend>Parent branches</legend>
          {canvas.branches
            .filter((b) => b.id !== branch.id)
            .map((b) => (
              <label key={b.id} className="check">
                <input
                  type="checkbox"
                  checked={parents.includes(b.id)}
                  onChange={(event) =>
                    setParents(event.target.checked ? [...parents, b.id] : parents.filter((p) => p !== b.id))
                  }
                />
                <span className="swatch" style={{ background: b.colour }} /> {branchName(b)}
              </label>
            ))}
        </fieldset>
      </section>
      <Notes key={branch.id} record={branch.id} notes={branch.notes} onSave={(notes) => update({ notes })} />
      <section aria-label="Branch nodes">
        <h3>Nodes ({members.length})</h3>
        <ul className="plain">
          {members.map((n) => (
            <li key={n.id}>
              <button className="link" onClick={() => onSelectNode(n.id)}>
                {nodeName(n)}
              </button>
              {n.step_id && <span className="muted small"> · {canvas.steps.find((s) => s.id === n.step_id)?.name}</span>}
            </li>
          ))}
        </ul>
        <div className="buttons">
          <button
            disabled={!members.some((n) => n.xyz)}
            onClick={() => setSterics(true)}
            title="Buried volume and steric maps of the branch's nodes (D81)"
          >
            Compare sterics
          </button>
        </div>
      </section>
      {sterics && (
        <CompareStericsDialog
          nodes={members.filter((n) => n.xyz)}
          title={`Nodes of “${branchName(branch)}”`}
          onClose={() => setSterics(false)}
        />
      )}
      {confirm && (
        <Modal
          title="Delete branch?"
          onClose={() => setConfirm(false)}
          actions={
            <>
              <button onClick={() => setConfirm(false)}>Cancel</button>
              <button
                className="danger"
                onClick={() =>
                  api.deleteBranch(branch.id).then(onDeleted, (err: unknown) => {
                    setConfirm(false)
                    setError(errorText(err))
                  })
                }
              >
                Delete branch
              </button>
            </>
          }
        >
          <p>
            “{branchName(branch)}” is deleted. Its {members.length} node{members.length === 1 ? ' is' : 's are'} kept, with
            no branch.
          </p>
        </Modal>
      )}
    </div>
  )
}

/** Choosing how to remove a group (D54): dissolve, or delete with everything in it. */
function RemoveGroupDialog({
  group,
  onClose,
  onDone,
}: {
  group: Group
  onClose: () => void
  onDone: () => void
}) {
  const [preview, setPreview] = useState<GroupDeletePreview | null>(null)
  const [choice, setChoice] = useState<'dissolve' | 'delete'>('dissolve')
  const [restore, setRestore] = useState(true)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.groupDeletePreview(group.id).then(setPreview, (err: unknown) => setError(errorText(err)))
  }, [group.id])
  const go = () =>
    (choice === 'dissolve' ? api.dissolveGroup(group.id, restore) : api.deleteGroup(group.id)).then(onDone, (err: unknown) =>
      setError(errorText(err)),
    )
  return (
    <Modal
      title="Remove group?"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button className="danger" disabled={!preview} onClick={go}>
            {choice === 'dissolve' ? 'Dissolve group' : 'Delete group with contents'}
          </button>
        </>
      }
    >
      {preview && (
        <div className="remove-group">
          <label className="check">
            <input type="radio" name="remove" checked={choice === 'dissolve'} onChange={() => setChoice('dissolve')} />
            <span>
              <strong>Dissolve</strong>: the {preview.members.length} members stay as nodes.
              {preview.group_transitions > 0 && ` The group's ${preview.group_transitions} transition(s) are removed.`}
            </span>
          </label>
          {choice === 'dissolve' && (
            <label className="check indent">
              <input type="checkbox" checked={restore} onChange={(event) => setRestore(event.target.checked)} />
              <span>Keep members in their branches (otherwise they have no branch)</span>
            </label>
          )}
          <label className="check">
            <input type="radio" name="remove" checked={choice === 'delete'} onChange={() => setChoice('delete')} />
            <span>
              <strong>Delete with contents</strong>: this deletes
            </span>
          </label>
          {choice === 'delete' && (
            <ul aria-label="Deleted with the group">
              {preview.members.map((m) => (
                <li key={m.id}>
                  the node “{m.label || 'Untitled node'}” with {m.calculation_count} calculation
                  {m.calculation_count === 1 ? '' : 's'}
                </li>
              ))}
              <li>
                {preview.all_transitions} transition{preview.all_transitions === 1 ? '' : 's'} touching the group or its
                members
              </li>
            </ul>
          )}
          <p className="muted small">Either way the change is recorded in the investigation history.</p>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

/** D88: a member can be taken out of the group and kept, with its calculations and edges, or
 * deleted (FR-IMP-11) after a confirmation that lists what goes with it (P3). */
function RemoveMemberDialog({
  group,
  member,
  canvas,
  onClose,
  onDone,
}: {
  group: Group
  member: Node
  canvas: Canvas
  onClose: () => void
  onDone: () => void
}) {
  const [preview, setPreview] = useState<NodeDeletePreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.deletePreview(member.id).then(setPreview, (err: unknown) => setError(errorText(err)))
  }, [member.id])
  const endName = (id: string) => {
    const group = canvas.groups.find((g) => g.id === id)
    return group ? group.label || 'Group' : nodeName(canvas.nodes.find((n) => n.id === id))
  }
  const last = group.member_ids.length < 2
  const representative = group.representative_id === member.id
  return (
    <Modal
      title="Remove member?"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button
            className="danger"
            disabled={!preview}
            onClick={() => api.deleteNode(member.id).then(onDone, (err: unknown) => setError(errorText(err)))}
          >
            Remove and delete
          </button>
          <button
            className="primary"
            disabled={last}
            onClick={() =>
              api.removeFromGroup(group.id, member.id).then(onDone, (err: unknown) => setError(errorText(err)))
            }
          >
            Keep as a node
          </button>
        </>
      }
    >
      {error && <p role="alert">{error}</p>}
      <p>
        {last
          ? `“${nodeName(member)}” is the group's last member; dissolve the group to keep it as a node.`
          : `Keep as a node: “${nodeName(member)}” leaves the group and stays beside it, with its calculations and edges${representative ? '. The group then has no representative until you pick one' : ''}.`}
      </p>
      {preview && (
        <>
          <p>
            Remove and delete: it is deleted, with its {preview.calculations} calculation
            {preview.calculations === 1 ? '' : 's'}
            {preview.transitions.length > 0 ? ' and these transitions:' : '.'}
          </p>
          {preview.transitions.length > 0 && (
            <ul aria-label="Transitions deleted with the member">
              {preview.transitions.map((t) => (
                <li key={t.id}>
                  {endName(t.source_id)} → {endName(t.target_id)}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Modal>
  )
}

/** D89: the order of a group's members, which the grid, column and row layouts follow. Each
 * move is saved at once, like the order of the reaction steps (FR-STEP-01). */
export function GroupOrderDialog({
  group,
  nodes,
  onClose,
  onChanged,
}: {
  group: Group
  nodes: Node[]
  onClose: () => void
  onChanged: () => void
}) {
  const [order, setOrder] = useState(group.member_ids)
  const saving = useRef(Promise.resolve())
  const [error, setError] = useState<string | null>(null)
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const move = (index: number, by: number) => {
    const ids = [...order]
    const [moved] = ids.splice(index, 1)
    ids.splice(index + by, 0, moved)
    setOrder(ids)
    // One save at a time, so quick clicks reach the backend in the order they were made.
    saving.current = saving.current.then(() =>
      api.reorderGroup(group.id, ids).then(
        () => {
          setError(null)
          onChanged()
        },
        (err: unknown) => setError(errorText(err)),
      ),
    )
  }
  return (
    <Modal title="Member order" onClose={onClose} actions={<button onClick={onClose}>Done</button>}>
      <p className="muted small">The grid, the column and the row all follow this order.</p>
      {error && <p role="alert">{error}</p>}
      <ol className="member-order" aria-label="Members in order">
        {order.map((id, index) => {
          const name = nodeName(byId.get(id))
          return (
            <li key={id} className="step-row">
              <span className="step-number">{index + 1}</span>
              <span className="member-order-name">{name}</span>
              <button className="small icon" aria-label={`Move ${name} up`} disabled={index === 0} onClick={() => move(index, -1)}>
                ↑
              </button>
              <button
                className="small icon"
                aria-label={`Move ${name} down`}
                disabled={index === order.length - 1}
                onClick={() => move(index, 1)}
              >
                ↓
              </button>
            </li>
          )
        })}
      </ol>
    </Modal>
  )
}

/** FR-GRP-01/02/05: members, the user's representative, branches in and out. */
export function GroupInspector({
  group,
  canvas,
  onChanged,
  onRemoved,
  onSelectNode,
  onSelectBranch,
  energy,
  onSinglePoint,
  asked,
}: {
  group: Group
  canvas: Canvas
  onChanged: () => void
  onRemoved: () => void
  onSelectNode: (id: string) => void
  onSelectBranch: (id: string) => void
  energy: { view: EnergyView | null; typeName: string; settings: Settings | null }
  /** D240: single points of these nodes on this computer */
  onSinglePoint?: (nodeIds: string[]) => void
  /** D184: an action asked from a right-click menu, the palette or a key. */
  asked?: Request | null
}) {
  const [error, setError] = useState<string | null>(null)
  const [removing, setRemoving] = useState(false)
  const [removingMember, setRemovingMember] = useState<Node | null>(null)
  const [sorted, setSorted] = useState(false)
  const [overlay, setOverlay] = useState(false)
  const [sterics, setSterics] = useState(false)
  const update = (fields: Parameters<typeof api.updateGroup>[1]) =>
    api.updateGroup(group.id, fields).then(
      () => {
        onChanged()
        return true
      },
      (err: unknown) => {
        setError(errorText(err))
        return false
      },
    )
  const byId = new Map(canvas.branches.map((b) => [b.id, b]))
  const listed = group.member_ids.map((id) => canvas.nodes.find((n) => n.id === id)).filter((n): n is Node => !!n)
  // FR-GRP-03: members can be sorted by energy at the view's level and type. Sorting only
  // orders the list; the representative stays the user's choice (EN-10).
  const valueOf = (id: string) => energy.view?.values[id]?.value ?? null
  const known = listed.map((m) => valueOf(m.id)).filter((v): v is number => v !== null)
  const lowest = known.length ? Math.min(...known) : null
  // D197: the members' populations, when the group shows them.
  const shares = group.show_populations ? (energy.view?.populations?.[group.id] ?? null) : null
  // D80: the members with coordinates, the representative first so it is the reference.
  const shapes = listed
    .filter((n) => n.xyz)
    .sort((a, b) => Number(b.id === group.representative_id) - Number(a.id === group.representative_id))
  const members =
    sorted && energy.view
      ? [...listed].sort((a, b) => (valueOf(a.id) ?? Infinity) - (valueOf(b.id) ?? Infinity))
      : listed
  const actions = groupActions(group, canvas)
  useRequest(asked, group.id, (action) => {
    const enabled = (key: string) => actions.some((a) => a.key === key && !a.disabled)
    if (action === 'remove') setRemoving(true)
    else if (action === 'overlay' && enabled('overlay')) setOverlay(true)
    else if (action === 'sterics' && enabled('sterics')) setSterics(true)
    else if (action === 'single-point' && enabled('single-point'))
      onSinglePoint?.(singlePointNodes([], [group], canvas).map((n) => n.id))
  })

  return (
    <div className="inspector" aria-label="Group inspector">
      <div className="inspector-head">
        <h2>{group.label || 'Group'}</h2>
        <span className="spacer" />
        <button className="danger" onClick={() => setRemoving(true)}>
          Remove group…
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      <section className="fields" aria-label="Details">
        <TextField key={group.id} label="Label" value={group.label} onCommit={(label) => update({ label })} />
        <label className="field">
          <span>Step</span>
          <select value={group.step_id ?? ''} onChange={(event) => update({ step_id: event.target.value || null })}>
            <option value="">No step</option>
            {canvas.steps.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name || 'Unnamed step'}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Outgoing branch</span>
          <select
            value={group.outgoing_branch_id ?? ''}
            onChange={(event) => update({ outgoing_branch_id: event.target.value || null })}
          >
            <option value="">None</option>
            {canvas.branches.map((b) => (
              <option key={b.id} value={b.id}>
                {branchName(b)}
              </option>
            ))}
          </select>
        </label>
        <div className="field">
          <span>Incoming branches</span>
          <span>
            {group.incoming_branch_ids.length
              ? group.incoming_branch_ids.map((id, i) => (
                  <span key={id}>
                    {i > 0 && ', '}
                    <button className="link" onClick={() => onSelectBranch(id)}>
                      {branchName(byId.get(id))}
                    </button>
                  </span>
                ))
              : '—'}
          </span>
        </div>
      </section>
      <section aria-label="Members">
        <h3>Members ({members.length})</h3>
        <p className="muted small">
          The representative is the member the outgoing path continues from. Only you choose it (D18).
        </p>
        {energy.view && (
          <label className="check">
            <input type="checkbox" checked={sorted} onChange={(event) => setSorted(event.target.checked)} />
            <span>Sort by {energy.typeName}</span>
          </label>
        )}
        <label className="check" title="The Boltzmann share of each member at the canvas's level and energy type (D197)">
          <input
            type="checkbox"
            checked={!!group.show_populations}
            onChange={(event) => update({ show_populations: event.target.checked })}
          />
          <span>Show populations on member cards</span>
        </label>
        {shares && (
          <p className={shares.status === 'ok' ? 'muted small' : 'notice'} role="status" aria-label="Populations">
            {populationSummary(shares).title}
          </p>
        )}
        <table className="members">
          <thead>
            <tr>
              <th>Representative</th>
              <th>Node</th>
              <th>Branch</th>
              {energy.view && <th>Δ{energy.typeName} from lowest</th>}
              {shares && <th>{shares.kind === 'transition_states' ? 'Flux share' : 'Population'}</th>}
              <th />
            </tr>
          </thead>
          {/* Uncontrolled, so a click shows at once; the key resets them to the stored choice. */}
          <tbody key={group.representative_id ?? 'none'}>
            <tr>
              <td>
                <input
                  type="radio"
                  name={`rep-${group.id}`}
                  aria-label="No representative"
                  defaultChecked={group.representative_id === null}
                  onChange={() => update({ representative_id: null })}
                />
              </td>
              <td colSpan={(energy.view ? 4 : 3) + (shares ? 1 : 0)} className="muted">
                none
              </td>
            </tr>
            {members.map((m) => (
              <tr key={m.id}>
                <td>
                  <input
                    type="radio"
                    name={`rep-${group.id}`}
                    aria-label={`Representative: ${nodeName(m)}`}
                    defaultChecked={group.representative_id === m.id}
                    onChange={() => update({ representative_id: m.id })}
                  />
                </td>
                <td>
                  <button className="link" onClick={() => onSelectNode(m.id)}>
                    {nodeName(m)}
                  </button>
                </td>
                <td className="muted">{m.branch_id ? branchName(byId.get(m.branch_id)) : '—'}</td>
                {energy.view && (
                  <td className="mono" title={energy.view.values[m.id]?.message ?? undefined}>
                    {formatDelta(
                      valueOf(m.id) !== null && lowest !== null ? (valueOf(m.id) as number) - lowest : null,
                      energy.settings,
                    )}
                  </td>
                )}
                {shares && (
                  <td className="mono" title={memberShare(shares, m.id).title}>
                    {memberShare(shares, m.id).text}
                  </td>
                )}
                <td>
                  <button
                    className="small icon danger"
                    aria-label={`Remove ${nodeName(m)} from the group`}
                    title="Remove from the group, keeping or deleting the node"
                    onClick={() => setRemovingMember(m)}
                  >
                    ×
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="buttons">
          {actions.map((action) => (
            <button
              key={action.key}
              disabled={action.disabled}
              onClick={() =>
                action.key === 'overlay'
                  ? setOverlay(true)
                  : action.key === 'single-point'
                    ? onSinglePoint?.(singlePointNodes([], [group], canvas).map((n) => n.id))
                    : setSterics(true)
              }
              title={action.title}
            >
              {action.label}
            </button>
          ))}
        </div>
        {shapes.length > MAX_OVERLAY && (
          <p className="muted small">
            An overlay holds up to {MAX_OVERLAY} structures. Select up to {MAX_OVERLAY} members on the canvas and use Overlay in 3D.
          </p>
        )}
      </section>
      <Notes key={group.id} record={group.id} notes={group.notes} onSave={(notes) => update({ notes })} />
      {overlay && <OverlayDialog nodes={shapes} onClose={() => setOverlay(false)} />}
      {sterics && (
        <CompareStericsDialog nodes={shapes} title={`Members of “${group.label || 'Group'}”`} onClose={() => setSterics(false)} />
      )}
      {removing && <RemoveGroupDialog group={group} onClose={() => setRemoving(false)} onDone={onRemoved} />}
      {removingMember && (
        <RemoveMemberDialog
          group={group}
          member={removingMember}
          canvas={canvas}
          onClose={() => setRemovingMember(null)}
          onDone={() => {
            setRemovingMember(null)
            onChanged()
          }}
        />
      )}
    </div>
  )
}

/** WF-07, D152: make a group of the selected nodes. Where paths meet is shown by edges, so the
 * dialog starts no branch; one can still be set as the group's outgoing branch in its inspector. */
function CreateGroupDialog({
  nodes,
  onClose,
  onDone,
}: {
  nodes: Node[]
  onClose: () => void
  onDone: (group: Group) => void
}) {
  const [label, setLabel] = useState('')
  const [error, setError] = useState<string | null>(null)
  return (
    <Modal
      title="Create group"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button
            className="primary"
            onClick={() =>
              api
                .createGroup(
                  nodes.map((n) => n.id),
                  label,
                )
                .then(onDone, (err: unknown) => setError(errorText(err)))
            }
          >
            Create
          </button>
        </>
      }
    >
      <p>{nodes.length} nodes become members of a new group. Each keeps its branch (D66).</p>
      <label className="field">
        <span>Group label</span>
        <input aria-label="Group label" value={label} onChange={(event) => setLabel(event.target.value)} />
      </label>
      <p className="muted small">Transitions into the group are optional (D14).</p>
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

/** FR-GRP-06, A20: add the selected nodes to an existing group. */
function AddToGroupDialog({
  group,
  nodes,
  canvas,
  onClose,
  onDone,
}: {
  group: Group
  nodes: Node[]
  canvas: Canvas
  onClose: () => void
  onDone: (group: Group) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const groupNames = new Map(canvas.groups.map((g) => [g.id, g.label || 'Group']))
  const moving = nodes.filter((n) => n.group_id)
  const title = group.label || 'Group'
  return (
    <Modal
      title="Add to group"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button
            className="primary"
            onClick={() =>
              api.addToGroup(group.id, nodes.map((n) => n.id)).then(onDone, (err: unknown) => setError(errorText(err)))
            }
          >
            Add {nodes.length} node{nodes.length === 1 ? '' : 's'}
          </button>
        </>
      }
    >
      <p>
        {nodes.map(nodeName).join(', ')} {nodes.length === 1 ? 'becomes a member' : 'become members'} of “{title}”.
        {nodes.length === 1 ? 'It keeps its branch' : 'Each keeps its branch'} (D66), which joins the group's incoming
        branches.
      </p>
      {moving.length > 0 && (
        <p className="muted small">
          Moved from another group:{' '}
          {moving.map((n) => `${nodeName(n)} (from “${groupNames.get(n.group_id!) ?? 'Group'}”)`).join(', ')}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

function describeSelection(nodes: Node[], groups: Group[]): string {
  const parts = []
  if (nodes.length) parts.push(`${nodes.length} node${nodes.length === 1 ? '' : 's'}`)
  if (groups.length) parts.push(`${groups.length} group${groups.length === 1 ? '' : 's'}`)
  return `${parts.join(' and ')} selected`
}

/** Actions on several selected nodes: assign step or branch, group them, overlay up to 12, or add
 * them to a group selected with them (A20). */
export function SelectionInspector({
  nodes,
  groups,
  canvas,
  onChanged,
  onGroupCreated,
  onSelectivity,
  onEquilibrium,
  onTsGuess,
  onLocalScanPath,
  onSinglePoint,
  onSettings,
  onRenumbered,
  onMerge,
  asked,
}: {
  nodes: Node[]
  groups: Group[]
  canvas: Canvas
  onChanged: () => void
  /** D243: a node saved in another's atom numbering by Match atoms, and whether it is new */
  onRenumbered?: (node: Node, derived: boolean) => void
  /** D238: a TS guess started on this computer */
  onTsGuess?: (job: LocalJob) => void
  /** D297: a scan path started on this computer */
  onLocalScanPath?: (job: LocalJob) => void
  /** D240: single points of these nodes on this computer */
  onSinglePoint?: (nodeIds: string[]) => void
  /** Settings › Local calculations */
  onSettings?: () => void
  onGroupCreated: (group: Group) => void
  /** D83: compare the selected items as the outcomes of a new selectivity. */
  onSelectivity: () => void
  /** D171: a conformer equilibrium of the selection. */
  onEquilibrium: () => void
  /** D184: an action asked from the selection's right-click menu or the palette. */
  asked?: Request | null
  /** D262: merge the second selected node into the first. */
  onMerge?: (nodes: [Node, Node]) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [adding, setAdding] = useState(false)
  const [overlay, setOverlay] = useState(false)
  const [sterics, setSterics] = useState(false)
  const [matching, setMatching] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [guessing, setGuessing] = useState(false)
  const scanEnds = scanPathEnds(nodes, groups, canvas)
  const assign = (fields: { step_id?: string | null; branch_id?: string | null }) =>
    Promise.all(nodes.map((n) => api.updateNode(n.id, fields))).then(
      () => {
        setError(null)
        onChanged()
      },
      (err: unknown) => {
        setError(errorText(err))
        onChanged()
      },
    )
  const free = nodes.filter((n) => !n.group_id)
  const target = groups.length === 1 ? groups[0] : null
  const joining = target ? nodes.filter((n) => n.group_id !== target.id) : []
  const actions = selectionActions(nodes, groups, canvas)
  const run = (key: string) => {
    if (!actions.some((a) => a.key === key && !a.disabled)) return
    if (key === 'add-to-group') setAdding(true)
    else if (key === 'create-group') setCreating(true)
    else if (key === 'overlay') setOverlay(true)
    else if (key === 'match') setMatching(true)
    else if (key === 'merge') onMerge?.([nodes[0], nodes[1]])
    else if (key === 'scan-path') setScanning(true)
    else if (key === 'ts-guess') setGuessing(true)
    else if (key === 'single-point') onSinglePoint?.(singlePointNodes(nodes, groups, canvas).map((n) => n.id))
    else if (key === 'sterics') setSterics(true)
    else if (key === 'selectivity') onSelectivity()
    else if (key === 'equilibrium') onEquilibrium()
  }
  useRequest(asked, 'selection', run)
  return (
    <div className="inspector" aria-label="Selection inspector">
      <div className="inspector-head">
        <h2>{describeSelection(nodes, groups)}</h2>
      </div>
      <ul className="plain">
        {groups.map((g) => (
          <li key={g.id}>Group “{g.label || 'Group'}”</li>
        ))}
        {nodes.map((n) => (
          <li key={n.id}>{nodeName(n)}</li>
        ))}
      </ul>
      {nodes.length > 0 && (
        <section className="fields" aria-label="Assign">
          <label className="field">
            <span>Set step</span>
            <select aria-label="Set step" value="" onChange={(event) => assign({ step_id: event.target.value === 'none' ? null : event.target.value })}>
              <option value="" disabled>
                Choose…
              </option>
              <option value="none">No step</option>
              {canvas.steps.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name || 'Unnamed step'}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Set branch</span>
            <select
              aria-label="Set branch"
              value=""
              onChange={(event) => assign({ branch_id: event.target.value === 'none' ? null : event.target.value })}
            >
              <option value="" disabled>
                Choose…
              </option>
              <option value="none">No branch</option>
              {canvas.branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {branchName(b)}
                </option>
              ))}
            </select>
          </label>
        </section>
      )}
      <div className="buttons">
        {actions.map((action) => (
          <button
            key={action.key}
            className={action.primary ? 'primary' : undefined}
            disabled={action.disabled}
            onClick={() => run(action.key)}
            title={action.title}
          >
            {action.label}
          </button>
        ))}
      </div>
      {groups.length === 0 && free.length !== nodes.length && (
        <p className="muted small">Some selected nodes are already in a group.</p>
      )}
      {groups.length > 1 && <p className="muted small">Select one group to add nodes to it.</p>}
      {target && nodes.length > 0 && joining.length === 0 && (
        <p className="muted small">The selected nodes are already in this group.</p>
      )}
      {error && <p role="alert">{error}</p>}
      {creating && (
        <CreateGroupDialog
          nodes={nodes}
          onClose={() => setCreating(false)}
          onDone={(group) => {
            setCreating(false)
            onGroupCreated(group)
          }}
        />
      )}
      {adding && target && (
        <AddToGroupDialog
          group={target}
          nodes={joining}
          canvas={canvas}
          onClose={() => setAdding(false)}
          onDone={(group) => {
            setAdding(false)
            onGroupCreated(group)
          }}
        />
      )}
      {overlay && nodes.length >= 2 && <OverlayDialog nodes={nodes} onClose={() => setOverlay(false)} />}
      {scanning && scanEnds && (
        <ScanPathDialog
          startId={scanEnds[0]}
          endId={scanEnds[1]}
          onClose={() => setScanning(false)}
          onStarted={(job) => onLocalScanPath?.(job)}
          onSettings={
            onSettings &&
            (() => {
              setScanning(false)
              onSettings()
            })
          }
        />
      )}
      {guessing && scanEnds && (
        <TsGuessDialog
          startId={scanEnds[0]}
          endId={scanEnds[1]}
          onClose={() => setGuessing(false)}
          onStarted={(job) => onTsGuess?.(job)}
          onSettings={
            onSettings &&
            (() => {
              setGuessing(false)
              onSettings()
            })
          }
        />
      )}
      {matching && nodes.length === 2 && (
        <AtomMatchDialog nodes={[nodes[0], nodes[1]]} onClose={() => setMatching(false)} onSaved={onRenumbered} />
      )}
      {sterics && (
        <CompareStericsDialog nodes={nodes.filter((n) => n.xyz)} title={describeSelection(nodes, [])} onClose={() => setSterics(false)} />
      )}
    </div>
  )
}

/** FR-BR-02: split a node's branch into new child branches. */
export function SplitDialog({
  node,
  branch,
  onClose,
  onDone,
}: {
  node: Node
  branch: Branch
  onClose: () => void
  onDone: (created: Branch[]) => void
}) {
  const base = branch.name || 'Branch'
  const [names, setNames] = useState([`${base}1`, `${base}2`])
  const [error, setError] = useState<string | null>(null)
  return (
    <Modal
      title="Split into branches"
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>Cancel</button>
          <button
            className="primary"
            disabled={names.length === 0}
            onClick={() =>
              api.splitNode(node.id, names.map((name) => ({ name }))).then(onDone, (err: unknown) => setError(errorText(err)))
            }
          >
            Create {names.length} branch{names.length === 1 ? '' : 'es'}
          </button>
        </>
      }
    >
      <p>
        New branches start at “{nodeName(node)}” with “{base}” as their parent. The node stays in “{base}”; assign later
        nodes to the new branches.
      </p>
      {names.map((name, i) => (
        <div key={i} className="add-row">
          <input
            aria-label={`New branch ${i + 1}`}
            value={name}
            onChange={(event) => setNames(names.map((n, j) => (j === i ? event.target.value : n)))}
          />
          <button className="small" aria-label={`Remove branch ${i + 1}`} onClick={() => setNames(names.filter((_, j) => j !== i))}>
            ×
          </button>
        </div>
      ))}
      <button className="small" onClick={() => setNames([...names, `${base}${names.length + 1}`])}>
        + Another branch
      </button>
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}
