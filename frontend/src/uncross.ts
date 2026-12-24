/**
 * D313: after the stress layout and `settle`, moves boxes so that arrows do not cross, unless
 * that makes the layout clearly worse. A local search: each round tries swapping two boxes,
 * turning a part that hangs off one box (about that box) and flipping a part held by two boxes
 * (across the line between them), and applies the move with the lowest cost change. Cost is the
 * layout's stress (the quantity ELK's stress layout minimises, over the boxes that move) plus
 * `weight` per crossing, where an arrow through a box that is not one of its ends counts as a
 * crossing too. Each round also tries nudging one box a short way. A move is accepted only if it
 * lowers the crossings (neither kind grows), creates no overlap (CLEAR, as `settle`) and lowers
 * the cost; a layout without crossings is returned as it is. Arrows are judged as straight lines between box centres. Pure and
 * deterministic.
 */
import { CLEAR, type Rect, type TidyLink } from './tidy'

/** A227: what one removed crossing is worth in stress: 1 is one joined pair of boxes drawn at
 * twice (or none of) its arrow length. */
export const CROSSING_WEIGHT = 2
const MAX_ROUNDS = 60
/** Safety net only: the search stops after this long and keeps what it has (ms). */
const BUDGET_MS = 600
/** Beyond this many moving boxes the flip move is skipped. */
const FLIP_LIMIT = 150
/** A swap only pairs boxes at most this many longest arrows apart. */
const SWAP_REACH = 2.5
const ANGLES = [45, 90, 135, 180, -45, -90, -135].map((d) => (d * Math.PI) / 180)
const DIRECTIONS = [0, 45, 90, 135, 180, 225, 270, 315].map((d) => (d * Math.PI) / 180)
/** A nudge moves one box this share of its arrows' length. */
const NUDGES = [0.15, 0.3, 0.5, 0.75, 1]

type Arrow = [number, number]

/** The arrows between boxes of `index`, each pair once, no self links. */
function arrowsBetween(index: Map<string, number>, links: TidyLink[]): Arrow[] {
  const seen = new Set<string>()
  const arrows: Arrow[] = []
  for (const l of links) {
    const a = index.get(l.source)
    const b = index.get(l.target)
    if (a === undefined || b === undefined || a === b) continue
    const key = a < b ? `${a}|${b}` : `${b}|${a}`
    if (seen.has(key)) continue
    seen.add(key)
    arrows.push([a, b])
  }
  return arrows
}

const side = (ax: number, ay: number, bx: number, by: number, px: number, py: number) =>
  Math.sign((bx - ax) * (py - ay) - (by - ay) * (px - ax))

/** Whether segments a-b and p-q cross properly (touching or collinear does not count). */
function segmentsCross(
  ax: number, ay: number, bx: number, by: number, px: number, py: number, qx: number, qy: number,
) {
  return (
    side(ax, ay, bx, by, px, py) * side(ax, ay, bx, by, qx, qy) < 0 &&
    side(px, py, qx, qy, ax, ay) * side(px, py, qx, qy, bx, by) < 0
  )
}

/** Whether segment a-b passes through the inside of the box centred (cx, cy), w by h (Liang-Barsky). */
function segmentThrough(
  ax: number, ay: number, bx: number, by: number, cx: number, cy: number, w: number, h: number,
) {
  let t0 = 0
  let t1 = 1
  const dx = bx - ax
  const dy = by - ay
  const clip = (p: number, q: number) => {
    if (p === 0) return q >= 0
    const t = q / p
    if (p < 0) {
      if (t > t1) return false
      if (t > t0) t0 = t
    } else {
      if (t < t0) return false
      if (t < t1) t1 = t
    }
    return true
  }
  const [x0, x1, y0, y1] = [cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2]
  if (!(clip(-dx, ax - x0) && clip(dx, x1 - ax) && clip(-dy, ay - y0) && clip(dy, y1 - ay))) return false
  if (t1 - t0 <= 1e-9) return false
  const mx = ax + dx * ((t0 + t1) / 2)
  const my = ay + dy * ((t0 + t1) / 2)
  return mx > x0 && mx < x1 && my > y0 && my < y1
}

/** How many pairs of arrows cross; arrows are straight lines between box centres. */
export function arrowCrossings(rects: Map<string, Rect>, links: TidyLink[]): number {
  const ids = [...rects.keys()]
  const index = new Map(ids.map((id, i) => [id, i]))
  const centres = ids.map((id): [number, number] => {
    const r = rects.get(id)!
    return [r.x + r.w / 2, r.y + r.h / 2]
  })
  const arrows = arrowsBetween(index, links)
  let count = 0
  for (let i = 0; i < arrows.length; i++)
    for (let j = i + 1; j < arrows.length; j++) {
      const [a, b] = arrows[i]
      const [p, q] = arrows[j]
      if (a === p || a === q || b === p || b === q) continue
      if (segmentsCross(...centres[a], ...centres[b], ...centres[p], ...centres[q])) count++
    }
  return count
}

/** Shortest-path distances from `from` over `adj` (neighbour, length), Infinity where unreachable. */
function distancesFrom(from: number, adj: [number, number][][]): Float64Array {
  const dist = new Float64Array(adj.length).fill(Infinity)
  const heap: [number, number][] = [[0, from]]
  dist[from] = 0
  while (heap.length) {
    // Pop the smallest.
    const top = heap[0]
    const last = heap.pop()!
    if (heap.length) {
      heap[0] = last
      for (let i = 0; ; ) {
        const [l, r] = [2 * i + 1, 2 * i + 2]
        let m = i
        if (l < heap.length && heap[l][0] < heap[m][0]) m = l
        if (r < heap.length && heap[r][0] < heap[m][0]) m = r
        if (m === i) break
        ;[heap[i], heap[m]] = [heap[m], heap[i]]
        i = m
      }
    }
    const [d, u] = top
    if (d > dist[u]) continue
    for (const [v, len] of adj[u]) {
      if (d + len >= dist[v]) continue
      dist[v] = d + len
      heap.push([d + len, v])
      for (let i = heap.length - 1; i > 0; ) {
        const parent = (i - 1) >> 1
        if (heap[parent][0] <= heap[i][0]) break
        ;[heap[parent], heap[i]] = [heap[i], heap[parent]]
        i = parent
      }
    }
  }
  return dist
}

/** The components of the graph `adj` without the boxes in `removed`, as lists of boxes. */
function componentsWithout(adj: number[][], removed: number[], among: number[]): number[][] {
  const gone = new Set(removed)
  const seen = new Set<number>()
  const parts: number[][] = []
  for (const start of among) {
    if (gone.has(start) || seen.has(start)) continue
    const part = [start]
    seen.add(start)
    for (let i = 0; i < part.length; i++)
      for (const v of adj[part[i]])
        if (!gone.has(v) && !seen.has(v)) {
          seen.add(v)
          part.push(v)
        }
    parts.push(part)
  }
  return parts
}

type Part = { pivot: number; other: number; part: number[] }

/**
 * Moves the boxes in `placed` so that fewer arrows cross, where that costs little stress (see
 * the file comment). `staying` boxes do not move but are arrows' ends and obstacles. `length` is
 * the length an arrow between two boxes should have, as given to ELK.
 */
// oxlint-disable-next-line complexity
export function uncross(
  placed: Map<string, Rect>,
  staying: Map<string, Rect>,
  links: TidyLink[],
  length: (a: Rect, b: Rect) => number,
  weight = CROSSING_WEIGHT,
): void {
  const started = Date.now()
  if (!(weight > 0)) return
  const n = placed.size
  const rects = [...placed.values(), ...staying.values()]
  const N = rects.length
  const index = new Map([...placed.keys(), ...staying.keys()].map((id, i) => [id, i]))
  const arrows = arrowsBetween(index, links)
  if (arrows.length < 2) return
  const cx = Float64Array.from(rects, (r) => r.x + r.w / 2)
  const cy = Float64Array.from(rects, (r) => r.y + r.h / 2)
  const [w, h] = [Float64Array.from(rects, (r) => r.w), Float64Array.from(rects, (r) => r.h)]
  const cx0 = Float64Array.from(cx)
  const cy0 = Float64Array.from(cy)

  const arrowsAt: number[][] = Array.from({ length: N }, () => [])
  arrows.forEach(([a, b], i) => {
    arrowsAt[a].push(i)
    arrowsAt[b].push(i)
  })
  const lengths = arrows.map(([a, b]) => length(rects[a], rects[b]))
  const longest = Math.max(...lengths)

  // The moving boxes' graph and its shortest-path distances: what ELK's stress layout saw.
  const adj: number[][] = Array.from({ length: n }, () => [])
  const weighted: [number, number][][] = Array.from({ length: n }, () => [])
  arrows.forEach(([a, b], i) => {
    if (a >= n || b >= n) return
    adj[a].push(b)
    adj[b].push(a)
    weighted[a].push([b, lengths[i]])
    weighted[b].push([a, lengths[i]])
  })
  const dist = new Float64Array(n * n)
  for (let i = 0; i < n; i++) dist.set(distancesFrom(i, weighted), i * n)
  const stress = (i: number, j: number) => {
    const d = dist[i * n + j]
    if (!Number.isFinite(d) || d === 0) return 0
    const e = Math.hypot(cx[i] - cx[j], cy[i] - cy[j]) - d
    return (e * e) / (d * d)
  }

  const crosses = (i: number, j: number) => {
    const [a, b] = arrows[i]
    const [p, q] = arrows[j]
    if (a === p || a === q || b === p || b === q) return false
    return segmentsCross(cx[a], cy[a], cx[b], cy[b], cx[p], cy[p], cx[q], cy[q])
  }
  const through = (i: number, k: number) => {
    const [a, b] = arrows[i]
    return k !== a && k !== b && segmentThrough(cx[a], cy[a], cx[b], cy[b], cx[k], cy[k], w[k], h[k])
  }

  // Parts to turn or flip depend on the graph only: found once.
  const component = new Array<number>(n).fill(-1)
  const sizes: number[] = []
  for (let s = 0; s < n; s++) {
    if (component[s] >= 0) continue
    const [part] = componentsWithout(adj, [], [s])
    for (const v of part) component[v] = sizes.length
    sizes.push(part.length)
  }
  const members = (c: number) => Array.from({ length: n }, (_, i) => i).filter((i) => component[i] === c)
  const turns: Part[] = []
  const flips: Part[] = []
  for (let a = 0; a < n; a++) {
    const among = members(component[a])
    for (const part of componentsWithout(adj, [a], among))
      if (part.length * 2 <= sizes[component[a]]) turns.push({ pivot: a, other: -1, part })
  }
  if (n <= FLIP_LIMIT)
    for (let a = 0; a < n; a++)
      for (let b = a + 1; b < n; b++) {
        if (component[a] !== component[b]) continue
        for (const part of componentsWithout(adj, [a, b], members(component[a])))
          if (part.length * 2 <= sizes[component[a]] && adj[a].some((v) => part.includes(v)) && adj[b].some((v) => part.includes(v)))
            flips.push({ pivot: a, other: b, part })
      }

  const inMove = new Int32Array(N)
  const arrowMark = new Int32Array(arrows.length)
  let stamp = 0

  /** Cost change of putting boxes `move` at (nx, ny), or null if the move is not accepted. */
  const evaluate = (move: number[], nx: number[], ny: number[], internal: boolean): number | null => {
    stamp++
    for (const m of move) inMove[m] = stamp
    for (let i = 0; i < move.length; i++) {
      const m = move[i]
      for (let k = 0; k < N; k++) {
        if (inMove[k] === stamp) continue
        if (Math.abs(nx[i] - cx[k]) < (w[m] + w[k]) / 2 + CLEAR && Math.abs(ny[i] - cy[k]) < (h[m] + h[k]) / 2 + CLEAR) return null
      }
    }
    if (internal)
      for (let i = 0; i < move.length; i++)
        for (let j = i + 1; j < move.length; j++)
          if (Math.abs(nx[i] - nx[j]) < (w[move[i]] + w[move[j]]) / 2 + CLEAR && Math.abs(ny[i] - ny[j]) < (h[move[i]] + h[move[j]]) / 2 + CLEAR) return null
    const touching: number[] = []
    for (const m of move) for (const i of arrowsAt[m])
        if (arrowMark[i] !== stamp) {
          arrowMark[i] = stamp
          touching.push(i)
        }
    const crossingCount = () => {
      let count = 0
      for (const i of touching)
        for (let j = 0; j < arrows.length; j++) if (j !== i && !(arrowMark[j] === stamp && j < i) && crosses(i, j)) count++
      return count
    }
    const throughCount = () => {
      let count = 0
      for (const i of touching) for (let k = 0; k < N; k++) if (through(i, k)) count++
      for (let i = 0; i < arrows.length; i++) if (arrowMark[i] !== stamp) for (const m of move) if (through(i, m)) count++
      return count
    }
    const stressSum = () => {
      let sum = 0
      for (const i of move) for (let j = 0; j < n; j++) if (j !== i && (inMove[j] !== stamp || j > i)) sum += stress(i, j)
      return sum
    }
    const [oldX, oldH, oldS] = [crossingCount(), throughCount(), stressSum()]
    const [ox, oy] = [move.map((m) => cx[m]), move.map((m) => cy[m])]
    const put = (xs: number[], ys: number[]) =>
      move.forEach((m, i) => {
        cx[m] = xs[i]
        cy[m] = ys[i]
      })
    put(nx, ny)
    let result: number | null = null
    const newX = crossingCount()
    const newH = throughCount()
    if (newX <= oldX && newH <= oldH && newX + newH < oldX + oldH) {
      const delta = stressSum() - oldS + weight * (newX + newH - oldX - oldH)
      if (delta < -1e-9) result = delta
    }
    put(ox, oy)
    return result
  }

  for (let round = 0; round < MAX_ROUNDS && Date.now() - started < BUDGET_MS; round++) {
    const hot = new Uint8Array(N)
    let any = false
    for (let i = 0; i < arrows.length; i++)
      for (let j = i + 1; j < arrows.length; j++)
        if (crosses(i, j)) {
          any = true
          for (const k of [...arrows[i], ...arrows[j]]) hot[k] = 1
        }
    // An arrow through a box counts as a crossing too: its ends and the box may move.
    for (let i = 0; i < arrows.length; i++)
      for (let k = 0; k < N; k++)
        if (through(i, k)) {
          any = true
          hot[arrows[i][0]] = hot[arrows[i][1]] = hot[k] = 1
        }
    if (!any) break

    let best: { delta: number; move: number[]; x: number[]; y: number[] } | null = null
    const budgetLeft = () => Date.now() - started < BUDGET_MS
    const consider = (move: number[], x: number[], y: number[], internal = false) => {
      if (!budgetLeft()) return
      const delta = evaluate(move, x, y, internal)
      if (delta !== null && (best === null || delta < best.delta)) best = { delta, move, x, y }
    }

    for (let u = 0; u < n; u++)
      for (let v = u + 1; v < n; v++) {
        if (!hot[u] && !hot[v]) continue
        if (Math.hypot(cx[u] - cx[v], cy[u] - cy[v]) > SWAP_REACH * longest) continue
        consider([u, v], [cx[v], cx[u]], [cy[v], cy[u]], true)
      }

    // A nudge: one box a quarter or half of its arrows' length in one of eight directions, for a
    // crossing that sits at the corner of a box.
    for (let u = 0; u < n; u++) {
      if (!hot[u] || !arrowsAt[u].length) continue
      const reach = arrowsAt[u].reduce((t, i) => t + lengths[i], 0) / arrowsAt[u].length
      for (const step of NUDGES)
        for (const angle of DIRECTIONS)
          consider([u], [cx[u] + step * reach * Math.cos(angle)], [cy[u] + step * reach * Math.sin(angle)])
    }

    const hasHot = (part: number[]) => part.some((m) => hot[m])
    for (const { pivot, part } of turns) {
      if (!hasHot(part)) continue
      const [px, py] = [cx[pivot], cy[pivot]]
      for (const angle of ANGLES) {
        const [c, s] = [Math.cos(angle), Math.sin(angle)]
        consider(
          part,
          part.map((m) => px + c * (cx[m] - px) - s * (cy[m] - py)),
          part.map((m) => py + s * (cx[m] - px) + c * (cy[m] - py)),
        )
      }
      const mid = [part.reduce((t, m) => t + cx[m], 0) / part.length - px, part.reduce((t, m) => t + cy[m], 0) / part.length - py]
      if (Math.hypot(...mid) > 1e-9) mirror(part, px, py, mid[0], mid[1], consider, cx, cy)
    }
    for (const { pivot, other, part } of flips) {
      if (!hasHot(part)) continue
      const [dx, dy] = [cx[other] - cx[pivot], cy[other] - cy[pivot]]
      if (Math.hypot(dx, dy) > 1e-9) mirror(part, cx[pivot], cy[pivot], dx, dy, consider, cx, cy)
    }

    const chosen = best as { move: number[]; x: number[]; y: number[] } | null
    if (!chosen) break
    chosen.move.forEach((m, i) => {
      cx[m] = chosen.x[i]
      cy[m] = chosen.y[i]
    })
  }

  // Write back the boxes that moved only, so the others keep their exact corners.
  const ids = [...placed.keys()]
  for (let i = 0; i < n; i++) {
    if (cx[i] === cx0[i] && cy[i] === cy0[i]) continue
    const r = placed.get(ids[i])!
    r.x = cx[i] - r.w / 2
    r.y = cy[i] - r.h / 2
  }
}

/** Offers `part` mirrored across the line through (px, py) along (dx, dy). */
function mirror(
  part: number[], px: number, py: number, dx: number, dy: number,
  consider: (move: number[], x: number[], y: number[]) => void, cx: Float64Array, cy: Float64Array,
) {
  const len = Math.hypot(dx, dy)
  const [ux, uy] = [dx / len, dy / len]
  const reflect = (m: number): [number, number] => {
    const [vx, vy] = [cx[m] - px, cy[m] - py]
    const along = vx * ux + vy * uy
    return [px + 2 * along * ux - vx, py + 2 * along * uy - vy]
  }
  const reflected = part.map(reflect)
  consider(part, reflected.map((p) => p[0]), reflected.map((p) => p[1]))
}
