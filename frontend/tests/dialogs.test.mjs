import assert from 'node:assert/strict'
import { test } from 'node:test'
import { closedWindows } from '../src/dialogs.ts'

// Listed in closedWindows as staying over a switch of investigation.
const STAY = ['picker', 'lockPrompt', 'cloning', 'upgrade', 'playgroundFor', 'detaching', 'shuttingDown', 'shortcuts']

const names = Object.keys(closedWindows({}, true, true))
const all = Object.fromEntries(names.map((name) => [name, `open ${name}`]))
const stayed = (leaving, opening) => {
  const after = closedWindows(all, leaving, opening)
  assert.deepEqual(Object.keys(after), names)
  return names.filter((name) => after[name] === all[name]).sort()
}

test('a switch of investigation closes every window but those listed', () => {
  assert.deepEqual(stayed(true, true), [...STAY].sort())
  const after = closedWindows(all, true, true)
  for (const name of names) if (!STAY.includes(name)) assert.ok(!after[name], name)
})

test('the Inspect window and the scan editor close only with an investigation, the discard dialog only on an opening', () => {
  assert.deepEqual(stayed(false, true), [...STAY, 'inspecting', 'scanEditing'].sort())
  assert.deepEqual(stayed(true, false), [...STAY, 'discarding'].sort())
  assert.deepEqual(stayed(false, false), [...STAY, 'inspecting', 'scanEditing', 'discarding'].sort())
})
