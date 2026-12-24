import { useEffect, useState } from 'react'
import { api, ApiError, type RemoteEntry, type RemoteListing, type RemoteServer } from '../api'
import { Modal } from './Modal'
import { nameFilter } from '../util'

// D122e: "Import from here" lists the files in the terminal's current directory on a server.
// One chosen output opens the import dialog; several open the batch import (D97). The files
// are copied down only then, into the investigation as any import is. The chosen files can
// instead be opened in the Inspect window (D123c), which imports nothing, several as a list to
// step through (D129), or in the scan editor (D138), which adds files to it the same way. The
// name filter is the file browser's (D78), but folders stay listed so
// the user can still move between them.

export type RemoteImport = { server: string; paths: string[]; batch: boolean }

function size(bytes: number | null): string {
  if (bytes === null) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} kB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

function when(seconds: number | null): string {
  return seconds === null
    ? ''
    : new Date(seconds * 1000).toLocaleString([], {
        dateStyle: 'short',
        timeStyle: 'short',
      })
}

function join(directory: string, name: string): string {
  return directory.endsWith('/') ? directory + name : `${directory}/${name}`
}

function parent(directory: string): string {
  const cut = directory.replace(/\/+$/, '').lastIndexOf('/')
  return cut <= 0 ? '/' : directory.slice(0, cut)
}

// oxlint-disable-next-line complexity
export function RemoteFilesDialog({
  server,
  purpose,
  onClose,
  onImport,
  onInspect,
  onScanEditor,
  onAdd,
}: {
  server: RemoteServer
  /** D134: one file picked for this purpose (e.g. "into the IRC of “TS-2”"): Import only. */
  purpose?: string
  onClose: () => void
  onImport?: (request: RemoteImport) => void
  onInspect?: (targets: { server: string; path: string }[]) => void
  /** D138: open the chosen files in the scan editor. */
  onScanEditor?: (targets: { server: string; path: string }[]) => void
  /** D138: the scan editor's "Add from <server>…": the chosen files go to it, nothing else. */
  onAdd?: (targets: { server: string; path: string }[]) => void
}) {
  const [listing, setListing] = useState<RemoteListing | null>(null)
  const [path, setPath] = useState<string | undefined>(undefined) // undefined: the terminal's directory
  const [all, setAll] = useState(false)
  const [filter, setFilter] = useState('')
  const [chosen, setChosen] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let stale = false
    api.remoteFiles(server.id, path).then(
      (result) => {
        if (stale) return
        setListing(result)
        setChosen(new Set())
        setFilter('')
        setError(null)
      },
      (err: unknown) => {
        if (!stale) setError(err instanceof ApiError && typeof err.detail === 'string' ? err.detail : String(err))
      },
    )
    return () => {
      stale = true
    }
  }, [server.id, path])

  const matches = nameFilter(filter)
  const shown: RemoteEntry[] = listing
    ? listing.entries.filter(
        (e) => e.kind === 'directory' || chosen.has(e.name) || ((all || e.output) && matches(e.name)),
      )
    : []
  const files = shown.filter((e) => e.kind === 'file')
  // Files the filter lets through that only "Show every file" would add.
  const hidden = listing
    ? listing.entries.filter((e) => e.kind === 'file' && matches(e.name) && !shown.includes(e)).length
    : 0
  const toggle = (name: string) => {
    const next = new Set(chosen)
    if (next.has(name)) next.delete(name)
    else next.add(name)
    setChosen(next)
  }
  const paths = listing ? [...chosen].sort().map((name) => join(listing.path, name)) : []
  const targets = paths.map((path) => ({ server: server.id, path }))

  return (
    <Modal
      title={onAdd ? `Add scans from ${server.name}` : `Import from ${server.name}${purpose ? ` ${purpose}` : ''}`}
      onClose={onClose}
      wide
      actions={
        onAdd ? (
          <>
            <button onClick={onClose}>Cancel</button>
            <button
              className="primary"
              disabled={paths.length === 0}
              onClick={() => onAdd(targets)}
              title="Copy the files down into the scan editor; those that meet the path are joined on"
            >
              Add{paths.length > 1 ? ` (${paths.length})` : ''}
            </button>
          </>
        ) : (
          <>
            <button onClick={onClose}>Cancel</button>
            {onScanEditor && (
              <button
                disabled={paths.length === 0}
                onClick={() => onScanEditor(targets)}
                title="Open the scans in the scan editor to join, reverse and cut them into one path, without importing them"
              >
                Scan editor{paths.length > 1 ? ` (${paths.length})` : ''}
              </button>
            )}
            {onInspect && (
              <button
                disabled={paths.length === 0}
                onClick={() => onInspect(targets)}
                title="Look at the files (steps, structures, convergence, modes) without importing them, one after another"
              >
                Inspect{paths.length > 1 ? ` (${paths.length})` : ''}
              </button>
            )}
            {!purpose && onImport && (
              <button
                disabled={paths.length === 0}
                onClick={() => onImport({ server: server.id, paths, batch: true })}
                title="Match each file to a node by its structure or name, as a folder import does"
              >
                Batch import{paths.length > 0 ? ` (${paths.length})` : ''}
              </button>
            )}
            {onImport && (
              <button
                className="primary"
                disabled={paths.length !== 1}
                onClick={() => onImport({ server: server.id, paths, batch: false })}
              >
                Import
              </button>
            )}
          </>
        )
      }
    >
      <div className="remote-files" aria-label="Files on the server">
        <p>
          <code>{listing?.path ?? server.cwd ?? '…'}</code>
          {listing && listing.path !== '/' && (
            <button className="link" onClick={() => setPath(parent(listing.path))}>
              Up
            </button>
          )}
          {path !== undefined && (
            <button className="link" onClick={() => setPath(undefined)}>
              Back to the terminal's directory
            </button>
          )}
        </p>
        {error && <p role="alert">{error}</p>}
        {!listing && !error && <p className="muted">Reading the directory…</p>}
        {listing && (
          <>
            <div className="remote-file-filter">
              <input
                type="search"
                aria-label="Filter by name"
                placeholder="Filter by name, e.g. .out or *SPQZ*.out"
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
                onKeyDown={(event) => {
                  // Escape clears the filter first rather than closing the dialog.
                  if (event.key === 'Escape' && filter) {
                    event.stopPropagation()
                    setFilter('')
                  }
                }}
              />
              <label className="check">
                <input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} />
                Show every file{hidden > 0 && !all ? ` (${hidden} more)` : ''}
              </label>
            </div>
            <div className="remote-file-scroll">
              <table className="remote-file-table" aria-label="Files">
                <thead>
                  <tr>
                    <th>
                      <input
                        type="checkbox"
                        aria-label="Choose every file shown"
                        checked={files.length > 0 && files.every((f) => chosen.has(f.name))}
                        onChange={(event) =>
                          setChosen(event.target.checked ? new Set(files.map((f) => f.name)) : new Set())
                        }
                      />
                    </th>
                    <th>Name</th>
                    <th>Size</th>
                    <th>Changed</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((entry) =>
                    entry.kind === 'directory' ? (
                      <tr key={entry.name}>
                        <td />
                        <td colSpan={3}>
                          <button className="link" onClick={() => setPath(join(listing.path, entry.name))}>
                            {entry.name}/
                          </button>
                        </td>
                      </tr>
                    ) : (
                      <tr key={entry.name}>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={entry.name}
                            checked={chosen.has(entry.name)}
                            onChange={() => toggle(entry.name)}
                          />
                        </td>
                        <td onClick={() => toggle(entry.name)}>{entry.name}</td>
                        <td className="number">{size(entry.size)}</td>
                        <td>{when(entry.modified)}</td>
                      </tr>
                    ),
                  )}
                  {files.length === 0 && (
                    <tr>
                      <td />
                      <td colSpan={3} className="muted">
                        No {all ? '' : 'output '}files {filter.trim() ? 'match the filter' : 'here'}.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <p className="muted small">
              One file opens the import dialog, or the Inspect window to look at it first; several go through the batch
              import, which matches each to a node, or can be looked at one after another in the Inspect window. Files
              are copied into the investigation; nothing changes on {server.name}.
            </p>
          </>
        )}
      </div>
    </Modal>
  )
}
