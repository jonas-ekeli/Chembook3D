// D235: playgrounds, working copies of an investigation kept in its playgrounds/ folder. The
// dialog that makes one from the start page, the band under the app bar while one is open, the
// confirmation that discards one, the review that merges one into its original, the undo of
// that merge from its history entry, and the dialog that makes one its own investigation (D236).

import { Fragment, useEffect, useMemo, useState } from 'react'
import {
  api,
  ApiError,
  type HistoryEntry,
  type Investigation,
  type MergeChange,
  type MergeResult,
  type MergeReview,
  type MergeUndo,
  type PlaygroundDetachPreview,
  type PlaygroundDiscardPreview,
  type PlaygroundInfo,
} from '../api'
import { Icon } from '../icons'
import { initialTicks, pick, sagaMoves, setTick, unpicked, type Ticks } from '../mergeTicks'
import { byteSize, errorText, nextPlaygroundName, relativeTime } from '../util'
import { FolderPicker } from './FolderPicker'
import { Modal } from './Modal'

export function NewPlaygroundDialog({
  original,
  folder,
  taken,
  onCancel,
  onMake,
}: {
  /** The original's name. */
  original: string
  folder: string
  /** The names of its playgrounds so far. */
  taken: string[]
  onCancel: () => void
  /** Makes it and opens it; a refusal is shown in the dialog. */
  onMake: (name: string) => Promise<void>
}) {
  const [name, setName] = useState(() => nextPlaygroundName(taken))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const make = () => {
    if (busy || !name.trim()) return
    setBusy(true)
    setError(null)
    onMake(name.trim()).then(
      () => setBusy(false),
      (err: unknown) => {
        setBusy(false)
        setError(errorText(err))
      },
    )
  }
  return (
    <Modal
      title="New playground"
      onClose={onCancel}
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={busy || !name.trim()} onClick={make}>
            {busy ? 'Making…' : 'Make and open'}
          </button>
        </>
      }
    >
      <p>
        A full working copy of <strong>{original}</strong> to try things in: its nodes, calculations, files, notes,
        analyses and canvas as they are now. The original is not changed.
      </p>
      <label className="field">
        <span>Name</span>
        <input
          aria-label="Playground name"
          value={name}
          maxLength={100}
          autoFocus
          onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') make()
          }}
        />
      </label>
      <p className="muted small">
        Kept in <code>{folder.replace(/[\\/]+$/, '')}/playgrounds/</code>, so it moves with the original; its files
        take no extra room on the same disk. It is never synced to GitHub.
      </p>
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

/** D235g: Discard…, sending a playground's folder to the recycle bin once its name, folder and size
 * are shown. The original is not touched. */
export function DiscardPlaygroundDialog({
  folder,
  onCancel,
  onDiscarded,
}: {
  folder: string
  onCancel: () => void
  onDiscarded: (discarded: PlaygroundDiscardPreview) => void
}) {
  const [preview, setPreview] = useState<PlaygroundDiscardPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let current = true
    api.playgroundDiscardPreview(folder).then(
      (found) => current && setPreview(found),
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [folder])
  const discard = () => {
    if (!preview || busy) return
    setBusy(true)
    setError(null)
    api.discardPlayground(folder).then(
      () => onDiscarded(preview),
      (err: unknown) => {
        setBusy(false)
        setError(errorText(err))
      },
    )
  }
  return (
    <Modal
      title={preview ? `Discard ${preview.name}?` : 'Discard playground?'}
      onClose={onCancel}
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          <button className="danger" disabled={!preview || busy || !!preview.refused} onClick={discard}>
            {busy ? 'Discarding…' : 'Discard'}
          </button>
        </>
      }
    >
      {preview ? (
        <>
          <p>
            Its folder goes to the recycle bin, with everything done in it since it was made. Its original,{' '}
            <strong>{preview.original_name}</strong>, is not changed.
          </p>
          <p className="muted small">
            <code>{preview.folder}</code>
            <br />
            {preview.files} {preview.files === 1 ? 'file' : 'files'}, {byteSize(preview.size)}
            {preview.frees < preview.size &&
              `; ${byteSize(preview.frees)} freed, since the rest are the original's files under a second name`}
            . You can restore it from the recycle bin.
          </p>
          {preview.refused && <p role="alert">{preview.refused}</p>}
        </>
      ) : (
        !error && <p className="muted">Looking at the playground…</p>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

/** D236: Make its own investigation…, moving a playground's folder out of its original to a place
 * chosen in the folder picker New investigation uses, by default next to the original under the
 * name the app bar shows, "Original (Playground)". It opens as an investigation of its own. */
export function DetachPlaygroundDialog({
  folder,
  onCancel,
  onDetached,
}: {
  folder: string
  onCancel: () => void
  onDetached: (opened: Investigation & { notice: string | null }) => void
}) {
  const [preview, setPreview] = useState<PlaygroundDetachPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let current = true
    api.playgroundDetachPreview(folder).then(
      (found) => current && setPreview(found),
      (err: unknown) => current && setError(errorText(err)),
    )
    return () => {
      current = false
    }
  }, [folder])
  if (!preview) {
    return (
      <Modal
        title="Make its own investigation"
        onClose={onCancel}
        actions={<button onClick={onCancel}>Cancel</button>}
      >
        {error ? <p role="alert">{error}</p> : <p className="muted">Looking at the playground…</p>}
      </Modal>
    )
  }
  const detach = (target: string, name: string) => {
    if (busy) return
    setBusy(true)
    setError(null)
    api.detachPlayground(folder, target, name).then(onDetached, (err: unknown) => {
      setBusy(false)
      setError(errorText(err))
    })
  }
  return (
    <FolderPicker
      mode="create"
      title={`Make ${preview.name} its own investigation`}
      chooseLabel={busy ? 'Moving…' : 'Move and open'}
      nameLabel="Name of the new investigation and its folder"
      initialName={preview.new_name}
      initialPath={preview.place}
      busy={busy}
      onCancel={onCancel}
      onChoose={detach}
    >
      <p>
        <strong>{preview.name}</strong> moves out of <strong>{preview.original_name}</strong> into the folder you
        choose, with everything done in it, and opens as an investigation of its own. It leaves the original's list and
        can no longer be merged
        {preview.merged && '; it was merged already, and opens for changes again'}. The original is not changed. This
        cannot be undone from the app.
      </p>
      {(preview.saga_jobs ?? 0) > 0 && (
        <p>{preview.saga_jobs === 1 ? '1 Saga job moves' : `${preview.saga_jobs} Saga jobs move`} with it.</p>
      )}
      {error && <p role="alert">{error}</p>}
    </FolderPicker>
  )
}

const KIND_TEXT: Record<MergeChange['kind'], string> = {
  added: 'Added',
  changed: 'Changed',
  removed: 'Removed',
  conflict: 'Conflict',
}

function show(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function ChangeRow({
  change,
  ticks,
  needs,
  onTick,
  onPick,
}: {
  change: MergeChange
  ticks: Ticks
  /** The labels of what it brings with it. */
  needs: string[]
  onTick: (on: boolean) => void
  onPick: (side: 'playground' | 'original') => void
}) {
  const conflicting = change.fields.filter((f) => f.conflict)
  return (
    <li className={`merge-change merge-${change.kind}`}>
      {change.kind === 'conflict' && !change.blocked ? (
        <div className="merge-pick" role="radiogroup" aria-label={`${change.label}: which version`}>
          <label className="check">
            <input
              type="radio"
              name={change.id}
              checked={ticks.picks[change.id] === 'playground'}
              onChange={() => onPick('playground')}
            />{' '}
            Playground's
          </label>
          <label className="check">
            <input
              type="radio"
              name={change.id}
              checked={ticks.picks[change.id] === 'original'}
              onChange={() => onPick('original')}
            />{' '}
            Original's
          </label>
        </div>
      ) : (
        <input
          type="checkbox"
          aria-label={change.label}
          checked={ticks.ticked.has(change.id)}
          disabled={!!change.blocked}
          onChange={(event) => onTick(event.target.checked)}
        />
      )}
      <div className="merge-what">
        <div>
          <span className="merge-kind">{KIND_TEXT[change.kind]}</span> <strong>{change.label}</strong>
          {/* "added" and "removed" say no more than the badge */}
          {change.summary && change.summary.toLowerCase() !== change.kind && (
            <span className="muted"> · {change.summary}</span>
          )}
        </div>
        {change.conflict && <div className="merge-reason">{change.conflict}</div>}
        {conflicting.map((f) => (
          <div key={f.field} className="muted small">
            {f.field}: playground {show(f.playground)} · original {show(f.original)} (was {show(f.base)})
          </div>
        ))}
        {change.blocked && <div className="merge-reason">{change.blocked}</div>}
        {needs.length > 0 && <div className="muted small">Brings {needs.join(', ')}</div>}
      </div>
    </li>
  )
}

/** D235h: the review of what merging a playground brings into its original: a tick box per change,
 * grouped by node, with conflicts to decide; Preview runs it without keeping anything. */
// oxlint-disable-next-line complexity
export function MergePlaygroundDialog({
  folder,
  review,
  onCancel,
  onMerged,
}: {
  folder: string
  review: MergeReview
  onCancel: () => void
  onMerged: (result: MergeResult) => void
}) {
  const changes = useMemo(() => review.sections.flatMap((s) => s.changes), [review])
  const byId = useMemo(() => new Map(changes.map((c) => [c.id, c])), [changes])
  const [ticks, setTicks] = useState<Ticks>(() => initialTicks(changes))
  const [moved, setMoved] = useState<string | null>(null)
  const [preview, setPreview] = useState<MergeResult | null>(null)
  const [busy, setBusy] = useState<'preview' | 'merge' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const waiting = unpicked(changes, ticks)
  const ticked = [...ticks.ticked]
  // D311: a Saga job moves to the original with its node; one that stays is no longer followed.
  const sagaJobs = review.saga_jobs ?? []
  const sagaStaysRunning = sagaJobs.filter((j) => j.unfinished && !sagaMoves(j, ticked, preview?.brought))

  const update = (next: ReturnType<typeof setTick>) => {
    setTicks(next.ticks)
    setPreview(null)
    setMoved(
      next.alsoTicked.length
        ? `Also ticked, as needed: ${next.alsoTicked.join(', ')}`
        : next.alsoUnticked.length
          ? `Also unticked, as they need it: ${next.alsoUnticked.join(', ')}`
          : null,
    )
  }
  const run = (what: 'preview' | 'merge') => {
    if (busy) return
    setBusy(what)
    setError(null)
    const call = what === 'preview' ? api.previewMerge(folder, ticked) : api.mergePlayground(folder, ticked)
    call.then(
      (result) => {
        setBusy(null)
        if (what === 'merge') onMerged(result)
        else setPreview(result)
      },
      (err: unknown) => {
        setBusy(null)
        setError(errorText(err, { blockers: true }))
      },
    )
  }
  const count = ticks.ticked.size
  return (
    <Modal
      title={`Merge ${review.playground.name} into ${review.original_name}`}
      wide
      onClose={onCancel}
      note={
        waiting.length > 0
          ? `Pick a version for ${waiting.length} conflict${waiting.length === 1 ? '' : 's'} first`
          : `${count} change${count === 1 ? '' : 's'} ticked`
      }
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          <button disabled={busy !== null || count === 0} onClick={() => run('preview')}>
            {busy === 'preview' ? 'Checking…' : 'Preview'}
          </button>
          <button
            className="primary"
            disabled={busy !== null || count === 0 || waiting.length > 0}
            onClick={() => run('merge')}
          >
            {busy === 'merge' ? 'Merging…' : 'Merge'}
          </button>
        </>
      }
    >
      <p>
        What <strong>{review.playground.name}</strong> added, changed and removed since it was made
        {review.changed_since > 0 &&
          `; ${review.original_name} itself changed ${review.changed_since} thing${review.changed_since === 1 ? '' : 's'} since`}
        . Removals are not ticked unless you tick them. Merging saves a copy of {review.original_name} in its backups
        folder first; afterwards the playground can be opened but not changed.
      </p>
      {!!review.warnings?.length && (
        <ul className="warnings" aria-label="Before merging">
          {review.warnings.map((w) => (
            <li key={w}>{w}. Review them on the playground's canvas (To review), or merge them as they are.</li>
          ))}
        </ul>
      )}
      {changes.length === 0 && <p className="muted">The playground has no changes to merge.</p>}
      {review.sections.map((section) => (
        <Fragment key={section.key}>
          <h3 className="merge-section">{section.title}</h3>
          <ul className="merge-list" aria-label={section.title}>
            {section.changes.map((change) => (
              <ChangeRow
                key={change.id}
                change={change}
                ticks={ticks}
                needs={change.requires.map((id) => byId.get(id)?.label ?? id)}
                onTick={(on) => update(setTick(changes, ticks, change.id, on))}
                onPick={(side) => update(pick(changes, ticks, change.id, side))}
              />
            ))}
          </ul>
        </Fragment>
      ))}
      {moved && <p className="muted small">{moved}</p>}
      {sagaJobs.length > 0 && (
        <>
          <h3 className="merge-section">Saga jobs</h3>
          <p className="muted small">
            Saga jobs on merged nodes move to {review.original_name} with their records; Work on its own stays off until
            you turn it on.
          </p>
          <ul className="merge-list" aria-label="Saga jobs">
            {sagaJobs.map((j) => (
              <li key={j.attempt}>
                {j.name} on {j.node_label ?? j.node_id} ({j.state}):{' '}
                {sagaMoves(j, ticked, preview?.brought) ? `moves to ${review.original_name}` : 'stays'}
              </li>
            ))}
          </ul>
          {sagaStaysRunning.length > 0 && (
            <ul className="warnings">
              {sagaStaysRunning.map((j) => (
                <li key={j.attempt}>
                  {j.name} on {j.node_label ?? j.node_id}: still {j.state} on Saga; it stays with the playground and is
                  no longer followed after the merge. Tick its node to bring it along, or wait for it to end.
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {preview && (
        <p role="status">
          Merging would add {preview.counts.added}, change {preview.counts.changed} and remove{' '}
          {preview.counts.removed} record{preview.counts.removed === 1 ? '' : 's'}
          {preview.brought.length > 0 &&
            `, bringing ${preview.brought.map((id) => byId.get(id)?.label ?? id).join(', ')} as needed`}
          .
          {preview.blockers.length > 0 && ` It cannot be merged: ${preview.blockers.join('; ')}`}
          {preview.saga_jobs?.notice && ` ${preview.saga_jobs.notice}`}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  )
}

function joined(items: string[]): string {
  return items.length <= 1 ? items.join('') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

/** One line per kind of change, with the records named (the first eight, then how many more). */
function Named({ verb, after, items }: { verb: string; after: string; items: string[] }) {
  if (!items.length) return null
  const shown = items.slice(0, 8)
  const more = items.length - shown.length
  return (
    <li>
      {verb} {items.length} {items.length === 1 ? 'record' : 'records'} {after}: {joined(shown.map((i) => `“${i}”`))}
      {more > 0 && ` and ${more} more`}
    </li>
  )
}

/** D235j: confirm undoing a playground's merge from its history entry, after showing what it
 * removes, brings back and puts back, or what blocks it. */
// oxlint-disable-next-line complexity
export function UndoMergeDialog({
  entry,
  onClose,
  onDone,
}: {
  entry: HistoryEntry
  onClose: () => void
  onDone: (result: MergeUndo) => void
}) {
  const [preview, setPreview] = useState<MergeUndo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.mergeUndoPreview(entry.id).then(setPreview, (err: unknown) => setError(errorText(err)))
  }, [entry.id])

  const blockers = preview?.blockers ?? []
  const name = preview?.name ?? (entry.new_value as { name?: string } | null)?.name ?? 'the playground'
  const confirm = () => {
    setBusy(true)
    api.undoMerge(entry.id).then(onDone, (err: unknown) => {
      setBusy(false)
      if (err instanceof ApiError && err.blockers && preview) setPreview({ ...preview, blockers: err.blockers })
      else setError(errorText(err))
    })
  }

  return (
    <Modal
      title={`Undo the merge of ${name}?`}
      onClose={onClose}
      actions={
        <>
          <button onClick={onClose}>{blockers.length ? 'Close' : 'Cancel'}</button>
          {preview && !blockers.length && (
            <button className="danger" disabled={busy} onClick={confirm}>
              Undo merge
            </button>
          )}
        </>
      }
    >
      {error && <p className="error">{error}</p>}
      {!preview && !error && <p className="muted">Checking what builds on this merge…</p>}
      {preview && blockers.length > 0 && (
        <>
          <p>This merge cannot be undone while later work builds on it:</p>
          <ul aria-label="What blocks the undo">
            {blockers.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
          <p className="muted">Undo or remove those first, then try again.</p>
        </>
      )}
      {preview && !blockers.length && (
        <>
          <ul aria-label="What the undo does">
            <Named verb="Removes" after="the merge added" items={preview.removed} />
            <Named verb="Brings back" after="the merge removed" items={preview.restored} />
            {preview.put_back.map((p) => (
              <li key={p.label}>
                Puts back the {joined(p.fields)} “{p.label}” had before the merge
              </li>
            ))}
            {preview.kept.map((k) => (
              <li key={k.label + k.field}>
                Keeps the {k.field} of “{k.label}” as it is: it was changed after the merge
              </li>
            ))}
            {(preview.saga_back ?? 0) > 0 && (
              <li>
                Moves {preview.saga_back} Saga job{preview.saga_back === 1 ? '' : 's'} back to {name}
              </li>
            )}
          </ul>
          <p className="muted">
            A copy of the investigation is saved in backups first. The history keeps the merge and records the undo.
            {preview.playground_back
              ? ` ${name} opens for changes again and can be merged again.`
              : ` ${name} is no longer there, so only this investigation changes.`}
          </p>
        </>
      )}
    </Modal>
  )
}

/** D235: says the open investigation is a playground, and of what. */
export function PlaygroundBand({
  playground,
  onOpenOriginal,
  onMerge,
  onDetach,
  onDiscard,
}: {
  playground: PlaygroundInfo
  onOpenOriginal: () => void
  /** D235h: Merge… (opens the original and its review). */
  onMerge: () => void
  /** D236: Make its own investigation… (asks where first). */
  onDetach: () => void
  /** D235g: Discard… (asks first). */
  onDiscard: () => void
}) {
  return (
    <div className="playground-band" role="note" aria-label="Playground">
      <Icon name="playground" />
      <span>
        <strong>{playground.name}</strong> is a playground of <strong>{playground.original_name}</strong>
        {playground.created_at && (
          <span className="muted">
            {' '}
            · made{' '}
            <time dateTime={playground.created_at} title={new Date(playground.created_at).toLocaleString()}>
              {relativeTime(playground.created_at)}
            </time>
          </span>
        )}
        {playground.merged_at && (
          <span className="muted">
            {' '}
            · merged{' '}
            <time dateTime={playground.merged_at} title={new Date(playground.merged_at).toLocaleString()}>
              {relativeTime(playground.merged_at)}
            </time>
            ; read-only
          </span>
        )}
      </span>
      {!playground.original_found && (
        <span className="playground-lost">
          <Icon name="warn" />
          Its original was not found in {playground.original_folder}
        </span>
      )}
      <span className="spacer" />
      <button
        className="quiet"
        disabled={!playground.original_found}
        title={playground.original_folder}
        onClick={onOpenOriginal}
      >
        Open original
      </button>
      {!playground.merged_at && (
        <button
          className="quiet"
          disabled={!playground.original_found}
          title="Open the original and review what this playground would bring into it"
          onClick={onMerge}
        >
          Merge…
        </button>
      )}
      <button
        className="quiet"
        title="Move this playground out of its original into a folder of its own (asks where first)"
        onClick={onDetach}
      >
        Make its own investigation…
      </button>
      <button className="quiet" title="Send this playground to the recycle bin (asks first)" onClick={onDiscard}>
        Discard…
      </button>
    </div>
  )
}
