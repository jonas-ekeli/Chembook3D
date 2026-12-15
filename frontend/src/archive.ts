// D315: small pure helpers of the Archive window.
import type { ArchiveRun } from './api'

/** A tick on the plan: `in` adds a choice, `out` leaves a planned file (or an output's job) out. */
export type Ticks = Record<string, 'in' | 'out'>

/** Untick or tick `path`, so that a file is never in `include` and `exclude` at once: a tick that
 * undoes an earlier opposite tick just removes it. `planned` says whether the plan lists it now. */
export function setTick(ticks: Ticks, path: string, planned: boolean): Ticks {
  const next = { ...ticks }
  if (planned) {
    // unticking a planned file; a choice ticked in is simply no longer ticked
    if (next[path] === 'in') delete next[path]
    else next[path] = 'out'
  } else if (next[path] === 'out') delete next[path]
  else next[path] = 'in'
  return next
}

/** The body's `include` and `exclude` lists. */
export function tickLists(ticks: Ticks): { include: string[]; exclude: string[] } {
  const paths = Object.keys(ticks).sort()
  return {
    include: paths.filter((p) => ticks[p] === 'in'),
    exclude: paths.filter((p) => ticks[p] === 'out'),
  }
}

/** The path on the server of an output's origin ("saga:/cluster/x.out"), or null for one that is
 * not on a server (imported from this computer). */
export function serverPath(origin: string): string | null {
  const found = /^[^:/\s]+:(\/.*)$/.exec(origin)
  return found ? found[1] : null
}

/** The run a report file belongs to: written beside the run's script as `<script>.report…tsv`
 * (D315b, A230-2). */
export function runOfReport(runs: ArchiveRun[], serverId: string, reportPath: string): ArchiveRun | null {
  const slash = reportPath.lastIndexOf('/')
  const folder = reportPath.slice(0, slash)
  const name = reportPath.slice(slash + 1)
  for (const run of runs) {
    if (run.server_id !== serverId || !run.script_path) continue
    const at = run.script_path.lastIndexOf('/')
    const stem = run.script_path.slice(at + 1).replace(/\.sh$/, '')
    if (run.script_path.slice(0, at) === folder && name.startsWith(`${stem}.report`)) return run
  }
  return null
}

/** Where the archive folder is likely to be, for the field's hint. */
export const LOCATION_HINT =
  'A folder the cluster can write, such as /nird/datapeak/NSxxxxK/chembook, or host:/path on another computer (copied with rsync over SSH).'
