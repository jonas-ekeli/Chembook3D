import assert from 'node:assert/strict'
import { test } from 'node:test'
import { setInvestigationIdentity } from '../src/api.ts'
import { draftKey, dropDraft, keepDraft, readDraft, stillToCome } from '../src/drafts.ts'

test('an earlier value of our own arriving keeps those sent after it; another one clears them', () => {
  const trail = [['a'], ['a', 'b'], ['a', 'b', 'c']]
  assert.deepEqual(stillToCome(trail, JSON.stringify(['a'])), [['a', 'b'], ['a', 'b', 'c']])
  assert.deepEqual(stillToCome(trail, JSON.stringify(['a', 'b', 'c'])), [])
  assert.deepEqual(stillToCome(trail, JSON.stringify(['x'])), [])
})

test('drafts of the same record id in two folders are kept apart, also without tab storage', () => {
  assert.equal(globalThis.sessionStorage?.getItem('chembook3d.none') ?? null, null)
  setInvestigationIdentity('C:/A')
  const original = draftKey('n1:notes')
  keepDraft(original, { text: 'mine', base: '' })
  setInvestigationIdentity('C:/A/playgrounds/Try')
  const playground = draftKey('n1:notes')
  assert.notEqual(playground, original)
  assert.equal(readDraft(playground), null)
  keepDraft(playground, { text: 'theirs', base: '' })
  assert.equal(readDraft(original).text, 'mine')
  dropDraft(original)
  assert.equal(readDraft(original), null)
  assert.equal(readDraft(playground).text, 'theirs')
})
