import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { api, ApiError, type FolderListing } from '../api'
import { Modal } from './Modal'

function join(parent: string, name: string): string {
  const sep = parent.includes('\\') && !parent.includes('/') ? '\\' : '/'
  return parent.endsWith(sep) ? parent + name : parent + sep + name
}

/** Choose a folder on this computer (FR-INV-02). A web page cannot read local paths, so the
 * backend lists folders. In "create" mode the user picks a parent folder and a new name; in
 * "folder" mode any folder, such as one of outputs (D263a). */
// oxlint-disable-next-line complexity
export function FolderPicker({
  mode,
  onCancel,
  onChoose,
  title,
  chooseLabel,
  initialName = '',
  initialPath,
  nameLabel,
  busy = false,
  problem,
  onEdit,
  children,
}: {
  mode: 'open' | 'create' | 'folder'
  onCancel: () => void
  onChoose: (folder: string, name: string) => void
  /** For other uses of a new folder, such as Open from GitHub (D71). */
  title?: string
  chooseLabel?: string
  initialName?: string
  /** The folder listed first (default: the home folder). */
  initialPath?: string
  nameLabel?: string
  /** The choice is being carried out: the button waits. */
  busy?: boolean
  /** Why the choice could not be carried out. */
  problem?: ReactNode
  /** Another folder or name is being chosen, so `problem` no longer applies. */
  onEdit?: () => void
  /** Said above the folders, such as what choosing does (D236). */
  children?: ReactNode
}) {
  const [listing, setListing] = useState<FolderListing | null>(null)
  const [pathInput, setPathInput] = useState('')
  const [name, setName] = useState(initialName)
  const [error, setError] = useState<string | null>(null)

  // Only the latest request may update the dialog: listing the home folder can finish after
  // a folder the user asked for later. A path typed while a listing loads is kept.
  const latest = useRef(0)
  const typed = useRef(false)
  const browse = useCallback((path?: string) => {
    const request = ++latest.current
    typed.current = false
    api
      .folders(path)
      .then((result) => {
        if (request !== latest.current) return
        setListing(result)
        if (!typed.current) setPathInput(result.path)
        setError(null)
      })
      .catch((err: unknown) => {
        if (request !== latest.current) return
        setError(err instanceof ApiError ? err.message : String(err))
      })
  }, [])

  useEffect(() => browse(initialPath), [browse, initialPath])
  // While a choice is carried out, moving about must not drop its answer.
  const go = (path: string) => {
    if (!busy) onEdit?.()
    browse(path)
  }

  const trimmed = name.trim()
  const canChoose =
    listing !== null &&
    (mode === 'open' ? listing.is_investigation : mode === 'folder' || trimmed.length > 0)
  const choose = () => {
    if (!listing || !canChoose || busy) return
    if (mode !== 'create') onChoose(listing.path, '')
    else onChoose(join(listing.path, trimmed), trimmed)
  }

  return (
    <Modal
      title={title ?? (mode === 'open' ? 'Open investigation' : mode === 'folder' ? 'Choose a folder' : 'New investigation')}
      onClose={onCancel}
      actions={
        <>
          <button onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={!canChoose || busy} onClick={choose}>
            {chooseLabel ?? (mode === 'open' ? 'Open' : mode === 'folder' ? 'Use this folder' : 'Create')}
          </button>
        </>
      }
    >
      {children}
      <form
        className="path-row"
        onSubmit={(event) => {
          event.preventDefault()
          go(pathInput)
        }}
      >
        <input
          aria-label="Folder path"
          value={pathInput}
          onChange={(event) => {
            typed.current = true
            setPathInput(event.target.value)
          }}
        />
        <button type="submit">Go</button>
      </form>
      {listing && (
        <div className="roots">
          {listing.roots.map((root) => (
            <button key={root} className="link" onClick={() => go(root)}>
              {root}
            </button>
          ))}
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {listing && (
        <ul className="folder-list" aria-label="Folders">
          {listing.parent && (
            <li>
              <button className="folder" onClick={() => go(listing.parent!)}>
                ↑ Up
              </button>
            </li>
          )}
          {listing.entries.map((entry) => (
            <li key={entry.path}>
              <button className="folder" onClick={() => go(entry.path)}>
                📁 {entry.name}
                {entry.is_investigation && <span className="badge">investigation</span>}
              </button>
            </li>
          ))}
          {listing.entries.length === 0 && <li className="muted">No subfolders</li>}
        </ul>
      )}
      {mode === 'open' && listing && !listing.is_investigation && (
        <p className="muted">Browse into a folder marked “investigation” to open it.</p>
      )}
      {mode === 'create' && (
        <label className="field">
          <span>{nameLabel ?? 'Name of the new investigation folder'}</span>
          <input
            aria-label="Investigation name"
            autoFocus
            value={name}
            onChange={(event) => {
              if (!busy) onEdit?.()
              setName(event.target.value)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') choose()
            }}
            placeholder="e.g. Ru-CAAC metathesis"
          />
        </label>
      )}
      {mode === 'create' && listing && trimmed && (
        <p className="muted">
          Creates <code>{join(listing.path, trimmed)}</code>
        </p>
      )}
      {problem && <p role="alert">{problem}</p>}
    </Modal>
  )
}
