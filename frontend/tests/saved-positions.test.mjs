import assert from 'node:assert/strict'
import { test } from 'node:test'
import { SavedPositions, withPositions } from '../src/savedPositions.ts'

const card = (id, x = 0) => ({ id, pos_x: x, pos_y: 0 })
const fetched = () => ({ nodes: [card('n'), card('other')], groups: [card('g')], sub_investigations: [card('b')] })
const xs = (canvas) => [...canvas.nodes, ...canvas.groups, ...canvas.sub_investigations].map((c) => c.pos_x)
const to = (x, ...ids) => Object.fromEntries(ids.map((id) => [id, { x, y: 0 }]))

test('nodes, groups and boxes are moved, other cards left as they are', () => {
  const canvas = fetched()
  const moved = withPositions(canvas, to(5, 'n', 'g', 'b'))
  assert.deepEqual(xs(moved), [5, 0, 5, 5])
  assert.equal(moved.nodes[1], canvas.nodes[1])
  assert.equal(withPositions({ nodes: [], groups: [] }, {}).sub_investigations, undefined)
})

test('a position being saved wins over every canvas, a saved one over those fetched before', () => {
  const saved = new SavedPositions()
  const settled = saved.record(to(5, 'n', 'g', 'b'))
  assert.deepEqual(xs(saved.apply(fetched(), 3)), [5, 0, 5, 5])
  assert.deepEqual(xs(saved.apply(fetched(), 4)), [5, 0, 5, 5])
  settled(true, 6) // fetches 1 to 6 had begun
  assert.deepEqual(xs(saved.apply(fetched(), 6)), [5, 0, 5, 5])
  assert.deepEqual(xs(saved.apply(fetched(), 7)), [0, 0, 0, 0])
  // Dropped by then, not only passed over.
  assert.deepEqual(xs(saved.apply(fetched(), 6)), [0, 0, 0, 0])
})

test('a failed save is forgotten, and an earlier save settling leaves a later one alone', () => {
  const saved = new SavedPositions()
  saved.record(to(5, 'n'))(false, 1)
  assert.deepEqual(xs(saved.apply(fetched(), 1)), [0, 0, 0, 0])

  for (const succeeded of [true, false]) {
    const first = saved.record(to(5, 'n', 'g'))
    saved.record(to(9, 'n'))
    first(succeeded, 1)
    // The card moved again is still being saved; the other follows the first save.
    assert.deepEqual(xs(saved.apply(fetched(), 2)), [9, 0, 0, 0])
    saved.clear()
  }
})

test('a save settling after the positions were cleared does nothing', () => {
  const saved = new SavedPositions()
  const old = saved.record(to(5, 'n'))
  saved.clear()
  assert.deepEqual(xs(saved.apply(fetched(), 1)), [0, 0, 0, 0])
  // The same record id in a playground (D235), moved there: the old save must not end it.
  saved.record(to(7, 'n'))
  old(true, 1)
  assert.deepEqual(xs(saved.apply(fetched(), 2)), [7, 0, 0, 0])
  old(false, 2)
  assert.deepEqual(xs(saved.apply(fetched(), 3)), [7, 0, 0, 0])
})
