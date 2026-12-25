import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { ApiError } from '../src/api.ts'
import {
  buildMechanismCommand,
  buildPaperCommand,
  closesCycle,
  errorText,
  fileName,
  nameFilter,
  ranges,
  sagaBudgetText,
  sagaResourcesText,
  sagaWatchText,
  scientific,
  withDisplacements,
} from '../src/util.ts'

// The examples the backend's `api/downloads.py` is tested on too (tests/test_downloads.py).
const shared = JSON.parse(readFileSync(new URL('../../tests/fixtures/file-names.json', import.meta.url), 'utf8'))

test('fileName gives the backend’s name for every shared example', () => {
  assert.ok(shared.cases.length >= 20)
  for (const { text, name } of shared.cases) assert.equal(fileName(text, shared.fallback), name, JSON.stringify(text))
})

test('fileName never leaves a character Windows refuses, nor a trailing dot or space', () => {
  const texts = [...shared.cases.map((c) => c.text), 'a <b>.', ' x?y*z ', 'end.\u0000']
  for (const text of texts) {
    const name = fileName(text, 'fallback')
    // eslint-disable-next-line no-control-regex
    assert.doesNotMatch(name, /[<>:"/\\|?*\x00-\x1f\x7f]/)
    assert.doesNotMatch(name, /[. ]$/)
    assert.doesNotMatch(name, /^ /)
    // It is a fixed point: a name already safe is kept as it is.
    assert.equal(fileName(name, 'fallback'), name)
  }
})

test('closesCycle: a pathway closes a cycle only by ending at a node it visited', () => {
  assert.equal(closesCycle(['a', 'b', 'c', 'a']), true)
  assert.equal(closesCycle(['a', 'b', 'c']), false)
  assert.equal(closesCycle(['a']), false)
  assert.equal(closesCycle([]), false)
})

test('ranges writes sorted runs with an en dash, whatever the input order', () => {
  assert.equal(ranges([10, 3, 4, 5, 6, 7]), '3–7, 10')
  assert.equal(ranges([1, 3]), '1, 3')
  assert.equal(ranges([2, 1]), '1–2')
  assert.equal(ranges([]), '')
})

test('nameFilter: plain text matches anywhere, a glob must match the whole name, case ignored', () => {
  const plain = nameFilter(' TS ')
  assert.equal(plain('int2_ts1.log'), true)
  assert.equal(plain('int2.log'), false)
  const glob = nameFilter('*.LOG')
  assert.equal(glob('ts1.log'), true)
  assert.equal(glob('ts1.log.bak'), false)
  assert.equal(nameFilter('ts?.out')('TS1.out'), true)
  assert.equal(nameFilter('ts?.out')('TS12.out'), false)
  // Regular expression characters in the text are literal.
  assert.equal(nameFilter('a+b(1)*')('a+b(1).xyz'), true)
  assert.equal(nameFilter('a.b*')('axb.xyz'), false)
  assert.equal(nameFilter('')('anything'), true)
})

test('scientific: plain between 0.01 and 1000, else a power of ten with a real minus', () => {
  assert.equal(scientific(null), 'n/a')
  assert.equal(scientific(0), '0')
  assert.equal(scientific(12.345), '12.3')
  assert.equal(scientific(1234), '1.23 × 10³')
  assert.equal(scientific(0.00012), '1.20 × 10⁻⁴')
  assert.equal(scientific(-5e12), '-5.00 × 10¹²')
  assert.equal(scientific(Infinity), '∞')
  assert.equal(scientific(-Infinity), '−∞')
})

test('withDisplacements adds one vector per atom line and keeps the header', () => {
  const xyz = '2\ncomment\nH 0 0 0\nH 0 0 0.74\n'
  const out = withDisplacements(xyz, [
    [0, 0, -0.1],
    [0, 0, 0.1],
  ])
  assert.deepEqual(out.split('\n'), ['2', 'comment', 'H 0 0 0 0.00000 0.00000 -0.10000', 'H 0 0 0.74 0.00000 0.00000 0.10000', ''])
  // An atom without a vector keeps its line.
  assert.equal(withDisplacements('1\n\nC 0 0 0', []), '1\n\nC 0 0 0')
})

test('ApiError says what a refusal without its own message was about', () => {
  const invalid = [
    { loc: ['body', 'charge'], msg: 'Input should be a valid integer' },
    { loc: ['query', 'wait'], msg: 'too large' },
    { loc: ['body', 'pairs', 0], msg: 'bad pair' },
    { loc: ['body'], msg: 'Field required' },
    { loc: ['path', 'id'], msg: 'bad id' },
  ]
  assert.equal(
    new ApiError(422, invalid).message,
    'charge: Input should be a valid integer; wait: too large; pairs: bad pair; and 2 more',
  )
  assert.equal(new ApiError(422, invalid.slice(3, 4)).message, 'Field required')
  assert.equal(new ApiError(422, { xyz_errors: [{ line: 3, message: 'no atom' }] }).message, 'line 3: no atom')
  assert.match(new ApiError(500, null).message, /^Something went wrong inside Chembook3D \(HTTP 500\)\./)
  assert.equal(new ApiError(503, 'busy').message, 'busy')
  assert.equal(new ApiError(404, null).message, 'Request failed (HTTP 404)')
})

test('errorText shows the blockers only when asked and when the backend sent some', () => {
  const error = new ApiError(409, { message: 'Refused', blockers: ['used by TS1', 'used by int2'] })
  assert.equal(errorText(error), 'Refused')
  assert.equal(errorText(error, { blockers: true }), 'used by TS1; used by int2')
  assert.equal(errorText(new ApiError(400, 'Bad'), { blockers: true }), 'Bad')
  assert.equal(errorText('plain'), 'plain')
})

test('Build mechanism from folder types the playbook command with the folder (D263a, D263h)', () => {
  assert.equal(buildMechanismCommand('/home/me/ru-caac', true), '/build-mechanism /home/me/ru-caac')
  assert.equal(
    buildMechanismCommand('C:\\Users\\Me\\Ru CAAC\\outputs', false),
    '/build-mechanism "C:\\Users\\Me\\Ru CAAC\\outputs" --no-literature',
  )
  // A line break or escape in a typed path is never a key pressed in the terminal.
  assert.equal(buildMechanismCommand(' /data/a\nb\x1b[A ', true), '/build-mechanism "/data/a b [A"')
  assert.equal(buildMechanismCommand('/data/"odd" name', true), '/build-mechanism "/data/odd name"')
})

test('Build mechanism from folder adds --no-gaps only when gaps are not filled (D265d)', () => {
  assert.equal(buildMechanismCommand('/data/ru', true, true), '/build-mechanism /data/ru')
  assert.equal(buildMechanismCommand('/data/ru', true, false), '/build-mechanism /data/ru --no-gaps')
  assert.equal(buildMechanismCommand('/data/r u', false, false), '/build-mechanism "/data/r u" --no-literature --no-gaps')
})

test('sagaWatchText says how the app follows Claude’s Saga jobs (D272g)', () => {
  const clock = () => '14:30'
  assert.equal(sagaWatchText(null), null)
  assert.equal(sagaWatchText({ following: 0, running: 0, paused: [], next_check: null }), null)
  assert.equal(
    sagaWatchText({ following: 2, running: 1, paused: [], next_check: '2026-11-29T13:30:00+00:00' }, clock),
    'Following 2 Saga jobs (1 running); Claude is woken when one ends. Next look at 14:30. Type to Claude at any time.',
  )
  assert.equal(
    sagaWatchText({ following: 1, running: 0, paused: ['Saga'], next_check: null }, clock),
    'Following 1 Saga job: paused until you log in to Saga again.',
  )
  const elsewhere = 'The Saga jobs of this investigation are followed by PC-A (last look 10:42).'
  assert.equal(
    sagaWatchText({ following: 1, running: 0, paused: [], next_check: null, elsewhere }, clock),
    `Not following 1 Saga job here: ${elsewhere}`,
  )
})

test('sagaBudgetText says what is left of the standing Saga budget (D272b)', () => {
  assert.equal(sagaBudgetText(null), null)
  assert.equal(
    sagaBudgetText({ server: 'Saga', budget: null }),
    'No standing budget is set on Saga, so each Saga submission asks you.',
  )
  assert.equal(
    sagaBudgetText({ server: 'Saga', budget: { jobs: 4, core_hours: 4000, left: 3040, in_flight: 1 } }),
    "Saga budget: 3040 of 4000 core-hours left, 1 of 4 jobs at once in flight (Chembook's own limit, not the project's quota).",
  )
  // D278: with the operator's job settings, the same for every kind or each kind's own.
  const same = { nodes: 1, cores: 40, hours: 24 }
  assert.equal(
    sagaBudgetText({ server: 'Saga', budget: null, resources: { parent: same, child: same, sp: same, scan: same } }),
    'No standing budget is set on Saga, so each Saga submission asks you. Jobs ask for 1 node × 40 cores × 24 h.',
  )
  assert.equal(
    sagaResourcesText({ parent: same, scan: { nodes: 2, cores: 20, hours: 48 } }),
    'Jobs ask for parents 1 node × 40 cores × 24 h, relaxed scans 2 nodes × 20 cores × 48 h.',
  )
})

test('Build mechanism from a paper types the files and the part, without quotes or control keys (FR-PANEL-17)', () => {
  assert.equal(buildPaperCommand(['/p/paper.pdf'], '  '), '/build-from-paper /p/paper.pdf')
  assert.equal(
    buildPaperCommand(['/p/my paper.pdf', '/p/si.xyz'], 'the "2a" cycle\x1b, Figure 4\n'),
    '/build-from-paper "/p/my paper.pdf" /p/si.xyz --part "the 2a cycle , Figure 4"',
  )
})
