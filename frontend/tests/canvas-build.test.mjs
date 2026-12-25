// D344: what the canvas marks of a pathway being built, and what a way's button says.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { candidateKey, cardMarks, offeredWays, wayEnergy, wayPoints } from '../src/canvasBuild.ts'

const way = (id, more) => ({ node_id: id, label: id.toUpperCase(), ...more })
const path = { ids: ['a', 'b'], choices: [way('c'), way('x', { against: true })], before: [way('z')] }

test('the ways offered and the pathway each would give, none against its arrow', () => {
  assert.deepEqual(
    offeredWays(path).map(({ side, id, candidate }) => [side, id, candidate]),
    [['after', 'c', ['a', 'b', 'c']], ['before', 'z', ['z', 'a', 'b']]],
  )
})

test('a way has the energy of the last or first point of its candidate', () => {
  const point = (id) => ({ id, is_ts: id === 'c', relative: 0.01, value: -1, message: null })
  const ways = offeredWays(path)
  // The server's answers: each candidate walked on one step beyond the node added (A247).
  const data = { candidates: [['a', 'b', 'c', 'd'], ['y', 'z', 'a', 'b']].map((ids) => ({ points: ids.map(point) })) }
  const points = wayPoints(data, ways)
  assert.deepEqual(ways.map((found) => points.get(candidateKey(found)).id), ['c', 'z'])

  assert.deepEqual(wayEnergy(point('c'), 'G', 'a', null), {
    ts: true,
    text: '6.28',
    title: '‡ ΔG 6.28 kcal/mol relative to a',
  })
  const none = wayEnergy({ is_ts: false, relative: null, value: -1, message: null }, 'G', 'a', null)
  assert.equal(none.text, 'n/a')
  assert.match(none.title, /reference has no value/)
})

test('the card standing for a record gets its marks; a record not drawn gets none', () => {
  const next = (id) => ({ side: 'after', id, label: id, title: id })
  const marks = cardMarks(
    { pathway: { colour: 'red', ids: ['a', 'hidden'], transitions: [], ways: [next('m1'), next('m2')] }, pointedAt: 'm2' },
    new Map([['a', 'a'], ['m1', 'group'], ['m2', 'group']]),
  )
  assert.deepEqual([...marks.keys()].sort(), ['a', 'group'])
  assert.equal(marks.get('a').step, true)
  assert.equal(marks.get('group').pointed, true)
  assert.deepEqual(marks.get('group').ways.map((found) => found.id), ['m1', 'm2'])
})
