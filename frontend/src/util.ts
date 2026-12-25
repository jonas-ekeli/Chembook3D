// Small helpers shared by the app and its read-only copy (D79).

import { ApiError, type Group, type Node, type StepFrame, type StepGrid } from './api'

/** D348, as `step_of` in services/steps.py: the node's own step, or else its group's. */
export function stepOf(node: Pick<Node, 'step_id' | 'group_id'>, groups: Group[]): string | null {
  return node.step_id ?? groups.find((group) => group.id === node.group_id)?.step_id ?? null
}

// A13: a pathway may end at a node it visited earlier, closing a catalytic cycle once.
export function closesCycle(ids: string[]): boolean {
  return ids.slice(0, -1).includes(ids[ids.length - 1])
}

/** `text` as a file name, by the backend's rule (api/downloads.py): each of <>:"/\|?* and each
 * control character becomes "_", spaces around it and dots at its end go; primes, spaces and
 * Greek letters stay. */
export function fileName(text: string, fallback: string): string {
  // eslint-disable-next-line no-control-regex
  const name = text.replace(/[<>:"/\\|?*\x00-\x1f\x7f]/g, '_').replace(/^ +/, '').replace(/[. ]+$/, '')
  return name || fallback
}

/** A colour token from index.css's :root (UI12 step 1, D174), for what paints outside CSS: the 3D
 * view, the terminals. Exported figures keep their own colours. */
export function colourToken(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

export function download(url: string, name: string) {
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
}

/** Save `blob` as the file `name`, freeing its object URL `revokeAfter` ms later. */
export function downloadBlob(blob: Blob, name: string, revokeAfter = 1000) {
  const url = URL.createObjectURL(blob)
  download(url, name)
  setTimeout(() => URL.revokeObjectURL(url), revokeAfter)
}

/** Build xyz text with a displacement vector per atom, which 3Dmol animates (FR-3D-03). */
export function withDisplacements(xyz: string, mode: number[][]): string {
  const lines = xyz.split(/\r?\n/)
  let atom = 0
  return lines
    .map((line, i) => {
      if (i < 2 || !line.trim()) return line
      const d = mode[atom++]
      return d ? `${line} ${d[0].toFixed(5)} ${d[1].toFixed(5)} ${d[2].toFixed(5)}` : line
    })
    .join('\n')
}

/** D219: what stands for each point of a 2D grid scan: the frame shown (its converged
 * structure, else its last so far), whether it converged, and its energy once it has. */
export function scanGridPoints(frames: StepFrame[], grid: StepGrid) {
  return grid.cells.map((_, k) => {
    const mine = frames.map((frame, n) => ({ frame, n })).filter(({ frame }) => frame.point === k + 1)
    const done = mine.filter(({ frame }) => frame.converged).at(-1)
    const chosen = done ?? mine.at(-1)
    return { n: chosen?.n ?? null, converged: Boolean(done), energy: done ? done.frame.energy : null }
  })
}

export function hartree(value: number | null | undefined, digits = 6): string {
  return value === null || value === undefined ? '—' : `${value.toFixed(digits)} Eh`
}

/** "3–7, 10": numbers as runs. */
export function ranges(numbers: number[]): string {
  const sorted = [...numbers].sort((a, b) => a - b)
  const runs: string[] = []
  for (let i = 0; i < sorted.length; ) {
    let j = i
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++
    runs.push(j > i ? `${sorted[i]}–${sorted[j]}` : String(sorted[i]))
    i = j + 1
  }
  return runs.join(', ')
}

/** The file browsers' name filter (D78), in the import dialog and in Import from here: plain
 * text matches names containing it; with * (any run of characters) or ? (one character) it must
 * match the whole name, as in a Linux shell. Case is ignored either way. */
export function nameFilter(text: string): (name: string) => boolean {
  const needle = text.trim().toLowerCase()
  if (!/[*?]/.test(needle)) return (name) => name.toLowerCase().includes(needle)
  const pattern = needle
    .split('')
    .map((c) => (c === '*' ? '.*' : c === '?' ? '.' : c.replace(/[.+^${}()|[\]\\]/g, '\\$&')))
    .join('')
  const glob = new RegExp(`^${pattern}$`, 's')
  return (name) => glob.test(name.toLowerCase())
}

/** The energy table's cell class (FR-EN-06): the energies are numbers; the last column holds
 * what the frequency job says against the point's role (D154). */
/** D177: the energy table's Export CSV tooltip, since the file keeps its own column order. */
export function csvTitle(type: string): string {
  return (
    `The file keeps its own column order (Label, Step, Branch, Level, E, H, G, G_qh, Thermochemistry, ` +
    `Free species, Δ${type}, Check) and has no Δ${type}‡ of step column`
  )
}

/** A caught error as the text shown to the user (D83, D86, D171). An ApiError's message is
 * already the backend's `detail` when that is text. With `blockers`, the reasons the backend
 * gave for refusing a change are shown instead, joined by "; ", when it sent some. */
export function errorText(err: unknown, options: { blockers?: boolean } = {}): string {
  if (options.blockers && err instanceof ApiError && err.blockers) return err.blockers.join('; ')
  return err instanceof Error ? err.message : String(err)
}

const SUPERSCRIPT: Record<string, string> = {
  '-': '⁻',
  '0': '⁰',
  '1': '¹',
  '2': '²',
  '3': '³',
  '4': '⁴',
  '5': '⁵',
  '6': '⁶',
  '7': '⁷',
  '8': '⁸',
  '9': '⁹',
}

/** 1234 as "1.23 × 10³"; between 0.01 and 1000 as a plain number. */
export function scientific(value: number | null): string {
  if (value === null) return 'n/a'
  if (!Number.isFinite(value)) return value > 0 ? '∞' : '−∞'
  if (value === 0) return '0'
  const size = Math.abs(value)
  if (size >= 0.01 && size < 1000) return value.toPrecision(3)
  const [mantissa, exponent] = value.toExponential(2).split('e')
  const power = String(Number(exponent))
    .split('')
    .map((c) => SUPERSCRIPT[c] ?? c)
    .join('')
  return `${mantissa} × 10${power}`
}

/** D263a: what "Build mechanism from folder…" types into the Claude panel: the playbook's
 * command (`.claude/commands/build-mechanism.md`), the folder in double quotes when it has
 * spaces, `--no-literature` when the start dialog's literature box is off (D263h) and
 * `--no-gaps` when its gaps box is off (D265d). One line,
 * without control characters; the panel presses Enter after it. */
export function buildMechanismCommand(folder: string, literature: boolean, gaps = true): string {
  return `/build-mechanism ${pathArgument(folder)}${literature ? '' : ' --no-literature'}${gaps ? '' : ' --no-gaps'}`
}

/** FR-PANEL-17, D343: what "Build mechanism from a paper…" types into the Claude panel
 * (`build-from-paper.md`): the paper, then its supporting files, then `--part` with what to
 * build when the person said it. */
export function buildPaperCommand(files: string[], part: string): string {
  const which = typedText(part).replace(/"/g, '')
  return `/build-from-paper ${files.map(pathArgument).join(' ')}${which ? ` --part "${which}"` : ''}`
}

/** Text to type into a terminal: no control characters, as each would be a key pressed. */
function typedText(text: string): string {
  return Array.from(text, (c) => (c < ' ' || c === '\x7f' ? ' ' : c))
    .join('')
    .trim()
}

/** A path as one argument of a typed command: in double quotes when it has spaces. */
function pathArgument(path: string): string {
  const typed = typedText(path)
  return /\s/.test(typed) ? `"${typed.replace(/"/g, '')}"` : typed
}

/** D223: a job limit in words, as the backend's `autonomy.limit_text`. */
export function limitText(seconds: number): string {
  if (seconds < 3600) return `${Math.round(seconds / 60)} minutes`
  const hours = seconds / 3600
  if (hours === 1) return '1 hour'
  return hours >= 48 && hours % 24 === 0 ? `${hours / 24} days` : `${hours} hours`
}

/** D272g: what the Claude panel says about the Saga jobs the app follows for Claude, or null. */
export function sagaWatchText(
  saga:
    | { following: number; running: number; paused: string[]; next_check: string | null; elsewhere?: string | null }
    | null
    | undefined,
  clock: (iso: string) => string = (iso) =>
    new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
): string | null {
  if (!saga || saga.following === 0) return null
  const jobs = saga.following === 1 ? '1 Saga job' : `${saga.following} Saga jobs`
  const running = saga.running ? ` (${saga.running} running)` : ''
  if (saga.elsewhere) return `Not following ${jobs} here: ${saga.elsewhere}` // D320c
  if (saga.paused.length) {
    return `Following ${jobs}${running}: paused until you log in to ${saga.paused.join(', ')} again.`
  }
  const next = saga.next_check ? ` Next look at ${clock(saga.next_check)}.` : ''
  return `Following ${jobs}${running}; Claude is woken when one ends.${next} Type to Claude at any time.`
}

/** D272a-b: the standing budget of unattended Saga node jobs in one line, as last read. */
export function sagaBudgetText(
  kept: { server: string; budget: SagaBudgetLine | null; resources?: SagaResources | null } | null | undefined,
): string | null {
  if (!kept) return null
  const budget = kept.budget
  const settings = kept.resources ? ` ${sagaResourcesText(kept.resources)}` : ''
  if (!budget) return `No standing budget is set on ${kept.server}, so each Saga submission asks you.${settings}`
  const jobs = budget.jobs === 1 ? '1 job' : `${budget.jobs} jobs`
  return (
    `Saga budget: ${budget.left} of ${budget.core_hours} core-hours left, ${budget.in_flight} of ${jobs} ` +
    `at once in flight (Chembook's own limit, not the project's quota).${settings}`
  )
}

type SagaBudgetLine = { jobs: number; core_hours: number; left: number; in_flight: number }
type SagaJobValues = { nodes: number; cores: number; hours: number }
/** D278: the job settings each kind of Saga node job is prepared with, as the operator set them. */
export type SagaResources = Record<string, SagaJobValues>

const SAGA_KINDS: Record<string, string> = {
  parent: 'parents',
  child: 'TS children',
  sp: 'single points',
  scan: 'relaxed scans',
}

/** D278: "Jobs ask for 1 node × 40 cores × 24 h." or each kind's when they differ. */
export function sagaResourcesText(resources: SagaResources): string {
  const one = (v: SagaJobValues) => `${v.nodes} ${v.nodes === 1 ? 'node' : 'nodes'} × ${v.cores} cores × ${v.hours} h`
  const entries = Object.entries(resources)
  if (entries.length === 0) return ''
  if (new Set(entries.map(([, v]) => one(v))).size === 1) return `Jobs ask for ${one(entries[0][1])}.`
  return `Jobs ask for ${entries.map(([kind, v]) => `${SAGA_KINDS[kind] ?? kind} ${one(v)}`).join(', ')}.`
}

/** "just now", "5 min ago", "2 h ago", "yesterday", "4 days ago", then the date. */
export function relativeTime(iso: string, now: Date = new Date()): string {
  const when = new Date(iso)
  const minutes = Math.round((now.getTime() - when.getTime()) / 60000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} h ago`
  const midnight = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  const days = Math.round((midnight(now) - midnight(when)) / 86400000)
  if (days <= 1) return 'yesterday'
  if (days < 7) return `${days} days ago`
  return when.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

/** D235: "Playground 1", or the first number not taken by the investigation's playgrounds. */
/** A file or folder size: "512 B", "84 kB", "3.2 MB", "1.25 GB". */
export function byteSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} kB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

export function nextPlaygroundName(taken: string[]): string {
  for (let n = 1; ; n++) if (!taken.includes(`Playground ${n}`)) return `Playground ${n}`
}
