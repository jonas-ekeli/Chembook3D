import assert from 'node:assert/strict'
import { test } from 'node:test'
import { cardEnergy, cardWarnings, levelWarnings } from '../src/cardEnergy.ts'

const FACTORS = { hartree: 1, 'kcal/mol': 627.5094740631 }
const settings = { energy_unit: 'kcal/mol', energy_factors: FACTORS, energy_decimals: { 'kcal/mol': 2 } }
const HELD = { code: 'W-CONSTRAINED', message: 'the structure at this level is from a scan or constrained job' }
const TEMP = { code: 'W-TEMP', message: 'H is at 300 K' }

function shown(check) {
  const view = {
    level: 'a~a',
    type: 'E',
    values: { n: { value: -1, check } },
    edges: {},
    reference_id: 'r',
    relative: { n: { value: 0.001, species: [], message: null, joined: true, check: null } },
  }
  return cardEnergy({ view, type: 'E', showEdges: false, referenceId: 'r', settings }, 'n')
}

test('D299: a replaced optimization warns on the card only while its level is shown', () => {
  const energy = shown({ code: HELD.code, message: HELD.message, issues: [HELD, TEMP] })
  assert.deepEqual(energy.issues, [HELD, TEMP])
  assert.match(energy.title, /⚠ the structure at this level is from a scan/)
  // W-TEMP is a note on the value, not a warning of the node's calculations.
  assert.deepEqual(cardWarnings([], energy), [`W-CONSTRAINED: ${HELD.message} (at the energy level shown)`])
  assert.deepEqual(cardWarnings([], null), [])
  assert.deepEqual(cardWarnings([], shown(null)), [])
})

test('D299: a warning the node already names is not said twice', () => {
  const own = [{ code: 'W-CONSTRAINED', message: 'scan or constrained job' }]
  const energy = shown({ code: HELD.code, message: HELD.message, issues: [HELD] })
  assert.deepEqual(levelWarnings(own, energy), [])
  assert.deepEqual(cardWarnings(own, energy), ['W-CONSTRAINED: scan or constrained job'])
})
