import assert from 'node:assert/strict'
import test from 'node:test'
import { runOfReport, serverPath, setTick, tickLists } from '../src/archive.ts'

test('a tick that undoes the opposite one removes it', () => {
  let ticks = setTick({}, '/a/x.chk', true) // unticked a planned file
  assert.deepEqual(tickLists(ticks), { include: [], exclude: ['/a/x.chk'] })
  ticks = setTick(ticks, '/a/x.chk', false) // it is a choice now: ticked again
  assert.deepEqual(tickLists(ticks), { include: [], exclude: [] })
  ticks = setTick(ticks, '/a/y.log', false)
  assert.deepEqual(tickLists(ticks), { include: ['/a/y.log'], exclude: [] })
  ticks = setTick(ticks, '/a/y.log', true)
  assert.deepEqual(tickLists(ticks), { include: [], exclude: [] })
})

test('server paths and the run of a report', () => {
  assert.equal(serverPath('saga:/cluster/a.out'), '/cluster/a.out')
  assert.equal(serverPath('C:\\x\\a.out'), null)
  const run = { id: 3, server_id: 'saga', script_path: '/home/u/archive-x-2026-12-15-3.sh' }
  const other = { id: 30, server_id: 'saga', script_path: '/home/u/archive-x-2026-12-15-30.sh' }
  const runs = [other, run]
  assert.equal(runOfReport(runs, 'saga', '/home/u/archive-x-2026-12-15-3.report-2.tsv')?.id, 3)
  assert.equal(runOfReport(runs, 'saga', '/home/u/archive-x-2026-12-15-30.report.tsv')?.id, 30)
  assert.equal(runOfReport(runs, 'betzy', '/home/u/archive-x-2026-12-15-3.report.tsv'), null)
})
