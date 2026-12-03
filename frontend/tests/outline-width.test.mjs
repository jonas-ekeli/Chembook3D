import assert from 'node:assert/strict'
import { test } from 'node:test'
import { clampOutlineWidth, outlineMax } from '../src/outlineWidth.ts'

// D300: the outline is 200 to 600 px wide and never more than half the window.
test('outline width: limits and half the window', () => {
  assert.equal(clampOutlineWidth(270, 1600), 270)
  assert.equal(clampOutlineWidth(50, 1600), 200)
  assert.equal(clampOutlineWidth(900, 1600), 600)
  assert.equal(outlineMax(1000), 500)
  assert.equal(clampOutlineWidth(600, 1000), 500)
  assert.equal(outlineMax(300), 200) // a tiny window never goes under the minimum
  assert.equal(clampOutlineWidth(Number.NaN, 1600), 270)
  assert.equal(clampOutlineWidth(Number.NaN, 400), 200)
})
