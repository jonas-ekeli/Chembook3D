import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { E2E_DIR, startPage } from './helpers.ts'

// T-UI-19, D115: a scan path that came back from its cloud session (a job made before D318) is imported by itself as a
// node between its two ends, shown as its edge's chip (D121), and the Cloud jobs list shows where each job stands.

const START = [
  ['O', 0.0, 0.0, 0.1173],
  ['H', 0.0, 0.7572, -0.4692],
  ['H', 0.0, -0.7572, -0.4692],
] as const
const END = [
  ['O', 0.0, 0.0, 0.1173],
  ['H', 0.0, 0.9, -0.2],
  ['H', 0.0, -0.7572, -0.4692],
] as const

function xyz(atoms: readonly (readonly [string, number, number, number])[], comment = ''): string {
  return `${atoms.length}\n${comment}\n${atoms.map(([e, x, y, z]) => `${e} ${x.toFixed(6)} ${y.toFixed(6)} ${z.toFixed(6)}`).join('\n')}\n`
}

/** Five structures from START to END with a top in the middle, as pathtools.py joins them. */
function path(): string {
  const energies = [-5.07, -5.06, -5.04, -5.05, -5.06]
  const call = 'xtb start.xyz --opt --input scan.inp --gfn 2 --chrg 0 --uhf 0'
  return energies
    .map((energy, i) => {
      const t = i / (energies.length - 1)
      const rows = START.map(([e, ...a], k) => [e, ...a.map((v, c) => v + t * (END[k][c + 1] as number - v))] as const)
      return xyz(rows as unknown as [string, number, number, number][], ` energy: ${energy.toFixed(10)} stage: 1 call: ${call}`)
    })
    .join('')
}

function git(cwd: string, ...args: string[]) {
  execFileSync('git', ['-c', 'user.name=Cloud', '-c', 'user.email=cloud@example.com', ...args], { cwd })
}

test('a finished scan path is imported by itself and listed under Cloud jobs', async ({ page }) => {
  test.slow() // a git push, a fetch and an import on a slow Windows runner
  const remote = join(E2E_DIR, 'scan-path-remote.git')
  mkdirSync(remote)
  git(remote, 'init', '-q', '--bare')
  git(remote, 'symbolic-ref', 'HEAD', 'refs/heads/main')

  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Scan path jobs')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Scan path jobs')
  expect((await page.request.post('/api/sync/link', { data: { url: remote } })).ok()).toBe(true)

  const ids: string[] = []
  for (const [label, atoms, x] of [['A', START, 100], ['B', END, 700]] as const) {
    const response = await page.request.post('/api/nodes', {
      data: { label, xyz: xyz(atoms), charge: 0, multiplicity: 1, pos_x: x, pos_y: 100 },
    })
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBe(true)
  const edgeId = ((await edge.json()) as { id: string }).id
  // A scan path job made before D318 (it can no longer be sent), as it is on disk.
  const folder = ((await (await page.request.get('/api/investigation')).json()) as { folder: string }).folder
  const jobId = `${new Date().toISOString().slice(0, 10)}-path-a-to-b`
  const record = join(folder, 'jobs', jobId, 'job.json')
  mkdirSync(join(folder, 'jobs', jobId), { recursive: true })
  writeFileSync(join(folder, 'jobs', jobId, 'job.md'), '# Scan path A to B\n')
  writeFileSync(
    record,
    JSON.stringify({
      id: jobId,
      name: 'Path A to B',
      created: new Date().toISOString(),
      inputs: [],
      state: 'draft',
      started: null,
      branch: null,
      commit: null,
      session_id: null,
      session_url: null,
      launch_error: null,
      fetched: null,
      kind: 'scan_path',
      scan_path: { start_id: ids[0], end_id: ids[1], start_label: 'A', end_label: 'B', edge_id: edgeId },
    }),
  )
  // It cannot be started again, whatever its state (A233-6).
  const refused = await page.request.post(`/api/jobs/${jobId}/start`)
  expect(refused.status()).toBe(422)
  expect(await refused.text()).toContain('before D318')

  // As if its cloud session had started (D93) and then pushed its result to a branch.
  const job = JSON.parse(readFileSync(record, 'utf-8')) as Record<string, unknown>
  writeFileSync(
    record,
    JSON.stringify({ ...job, state: 'started', session_id: 'session_01E2EScanPath', session_url: 'https://claude.ai/code/session_01E2EScanPath' }),
  )
  const cloud = join(E2E_DIR, 'scan-path-cloud')
  git(E2E_DIR, 'clone', '-q', remote, cloud)
  git(cloud, 'checkout', '-q', '-b', 'claude/scan-path')
  mkdirSync(join(cloud, 'jobs', jobId, 'outputs'), { recursive: true })
  writeFileSync(join(cloud, 'jobs', jobId, 'outputs', 'path.xyz'), path())
  writeFileSync(
    join(cloud, 'jobs', jobId, 'result.json'),
    JSON.stringify({ job: jobId, status: 'done', summary: 'One scan of the O–H distance reached the end.', outputs: [] }),
  )
  git(cloud, 'add', '-A')
  git(cloud, 'commit', '-q', '-m', 'Scan path')
  git(cloud, 'push', '-q', 'origin', 'claude/scan-path')

  // A draft xTB job made before D318 stays listed, with its Start disabled and the reason shown.
  const draftId = `${new Date().toISOString().slice(0, 10)}-old-xtb-optimization`
  mkdirSync(join(folder, 'jobs', draftId), { recursive: true })
  writeFileSync(join(folder, 'jobs', draftId, 'job.md'), '# Old xTB optimization\n')
  writeFileSync(
    join(folder, 'jobs', draftId, 'job.json'),
    JSON.stringify({ id: draftId, name: 'Old xTB optimization', created: new Date().toISOString(), inputs: [], state: 'draft', fetched: null }),
  )

  // Opening the investigation checks at once (then every few minutes).
  await page.reload()
  await expect(
    page.getByRole('status').filter({ hasText: 'Scan path imported as “Path A to B”, shown as a chip on its edge' }),
  ).toBeVisible({ timeout: 30_000 })
  // D121, A68: the path comes back on its edge only, as the edge's chip.
  await expect(page.locator('.edge-label .scan-path-chip')).toHaveText(/^xTB path · top /)
  await expect(page.getByRole('group', { name: 'Node Path A to B', exact: true })).toHaveCount(0)

  await page.getByRole('button', { name: 'Cloud jobs' }).click()
  const jobs = page.getByRole('dialog', { name: 'Cloud jobs' })
  const row = jobs.getByRole('row', { name: /A to B/ })
  await expect(row).toContainText('Scan path from “A” to “B”')
  await expect(row).toContainText('Imported')
  await expect(row).toContainText('One scan of the O–H distance reached the end.')
  await expect(row.getByRole('link', { name: 'Open' })).toHaveAttribute('href', 'https://claude.ai/code/session_01E2EScanPath')
  const draft = jobs.getByRole('row', { name: /Old xTB optimization/ })
  await expect(draft.getByRole('button', { name: 'Start' })).toBeDisabled()
  await expect(draft).toContainText('made before D318')
  await row.getByRole('button', { name: 'Show node' }).click()
  await expect(jobs).toHaveCount(0)
  await expect(page.getByLabel('Node inspector')).toBeVisible()
  await expect(page.getByLabel('Node inspector').getByRole('heading', { name: 'Path A to B' })).toBeVisible()
})
