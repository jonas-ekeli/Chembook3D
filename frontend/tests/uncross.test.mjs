import assert from 'node:assert/strict'
import { test } from 'node:test'
import { CLEAR } from '../src/tidy.ts'
import { arrowCrossings, uncross } from '../src/uncross.ts'

const W = 120
const H = 60
/** A box of the usual size with its centre at (x, y). */
const at = (x, y) => ({ x: x - W / 2, y: y - H / 2, w: W, h: H })
const link = (source, target) => ({ source, target })
const length = () => 300
const apart = (a, b) =>
  a.x + a.w + CLEAR <= b.x || b.x + b.w + CLEAR <= a.x || a.y + a.h + CLEAR <= b.y || b.y + b.h + CLEAR <= a.y
const snapshot = (m) => new Map([...m].map(([id, r]) => [id, { ...r }]))
function assertApart(...maps) {
  const all = maps.flatMap((m) => [...m])
  for (let i = 0; i < all.length; i++)
    for (let j = i + 1; j < all.length; j++) assert.ok(apart(all[i][1], all[j][1]), `${all[i][0]} and ${all[j][0]} overlap`)
}

test('a layout without crossings is returned exactly unchanged', () => {
  const placed = new Map([['a', at(0, 0)], ['b', at(300, 0)], ['c', at(600, 10)], ['d', at(300, 300)]])
  const links = [link('a', 'b'), link('b', 'c'), link('b', 'd')]
  const before = snapshot(placed)
  uncross(placed, new Map(), links, length)
  assert.deepEqual(placed, before)
})

test('a 4-cycle drawn as a bow-tie comes out without crossings, and weight 0 leaves it alone', () => {
  const make = () => new Map([['a', at(0, 0)], ['b', at(300, 300)], ['c', at(300, 0)], ['d', at(0, 300)]])
  const links = [link('a', 'b'), link('b', 'c'), link('c', 'd'), link('d', 'a')]
  const placed = make()
  assert.equal(arrowCrossings(placed, links), 1)
  uncross(placed, new Map(), links, length)
  assert.equal(arrowCrossings(placed, links), 0)
  assertApart(placed)
  const kept = make()
  uncross(kept, new Map(), links, length, 0)
  assert.deepEqual(kept, make())
})

test('a leaf placed across a hexagon is brought round; the cycle stays', () => {
  const ring = ['a', 'b', 'c', 'd', 'e', 'f']
  const placed = new Map(ring.map((id, i) => [id, at(300 * Math.cos((i * Math.PI) / 3), 300 * Math.sin((i * Math.PI) / 3))]))
  placed.set('leaf', { ...at(-355, 205), w: 100 }) // beyond the far side, its arrow to a crosses the ring
  const links = [...ring.map((id, i) => link(id, ring[(i + 1) % 6])), link('a', 'leaf')]
  assert.ok(arrowCrossings(placed, links) > 0)
  const before = snapshot(placed)
  const staying = new Map([['s', at(0, 900)]])
  uncross(placed, staying, links, (a, b) => (a.w === W && b.w === W ? 300 : 700))
  assert.equal(arrowCrossings(new Map([...placed, ...staying]), links), 0)
  for (const id of ring) assert.deepEqual(placed.get(id), before.get(id))
  assert.notDeepEqual(placed.get('leaf'), before.get('leaf'))
  assert.deepEqual(staying.get('s'), at(0, 900))
  assertApart(placed, staying)
})

test('K3,3 ends, never gets more crossings, and no boxes overlap', () => {
  const top = ['a', 'b', 'c']
  const bottom = ['x', 'y', 'z']
  const placed = new Map([
    ...top.map((id, i) => [id, at(i * 260, 0)]),
    ...bottom.map((id, i) => [id, at(i * 260 + 100, 400)]),
  ])
  const links = top.flatMap((t) => bottom.map((b) => link(t, b)))
  const before = arrowCrossings(placed, links)
  uncross(placed, new Map(), links, length)
  assert.ok(arrowCrossings(placed, links) <= before)
  assert.ok(arrowCrossings(placed, links) >= 1) // K3,3 is not planar
  assertApart(placed)
})

test('an arrow through a box counts as a crossing: the box or an end moves off it', () => {
  const placed = new Map([['a', at(0, 0)], ['b', at(600, 0)], ['c', at(300, 0)], ['d', at(300, 300)]])
  const links = [link('a', 'b'), link('c', 'd')]
  assert.equal(arrowCrossings(placed, links), 0)
  uncross(placed, new Map(), links, length)
  const centre = (r) => [r.x + r.w / 2, r.y + r.h / 2]
  const [[ax, ay], [bx, by]] = [centre(placed.get('a')), centre(placed.get('b'))]
  const c = placed.get('c')
  for (let t = 0; t <= 1; t += 0.01) {
    const [x, y] = [ax + (bx - ax) * t, ay + (by - ay) * t]
    assert.ok(!(x > c.x && x < c.x + c.w && y > c.y && y < c.y + c.h), 'the arrow a-b still passes through c')
  }
  assertApart(placed)
})
