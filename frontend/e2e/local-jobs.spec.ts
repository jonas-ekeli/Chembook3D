import { expect, test } from '@playwright/test'
import { E2E_DIR, startPage } from './helpers.ts'
import { WATER } from './local-jobs-helpers.ts'

// T-UI-83, D213: Refine geometry runs on this computer (here the worker's test method with the
// app's own Python, playwright.config.ts), Local jobs follows it, and its result is imported onto
// the node by itself; a running job can be cancelled.

test('a refine on this computer is followed under Local jobs and imported onto its node', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local refine')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local refine')
  const ids: Record<string, string> = {}
  for (const label of ['water', 'second']) {
    const response = await page.request.post('/api/nodes', { data: { label, xyz: WATER, pos_x: label === 'water' ? 0 : 400 } })
    expect(response.ok()).toBeTruthy()
    ids[label] = (await response.json()).id
  }
  await page.reload()

  // Settings shows the tools as installed (the test's stand-in) with the cores to use.
  await page.getByRole('button', { name: 'Settings' }).click()
  const settings = page.getByRole('dialog', { name: 'Settings' })
  await settings.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name: 'Local calculations' }).click()
  await expect(settings.getByRole('heading', { name: 'Local calculations This computer' })).toBeVisible()
  await expect(settings.getByLabel('Local tools status')).toHaveText(/^Installed/)
  await expect(settings.getByLabel('Cores for local jobs')).toBeVisible()
  // D216: g-xTB is an optional install of its own.
  await expect(settings.getByLabel('g-xTB status')).toHaveText('Not installed')
  await expect(settings.getByRole('button', { name: 'Install g-xTB' })).toBeEnabled()
  // T-UI-105, D237: MACE-OMOL-0 too, offered only once its licence is accepted.
  await expect(settings.getByLabel('MACE status')).toHaveText('Not installed')
  const installMace = settings.getByRole('button', { name: 'Install MACE-OMOL-0' })
  await expect(installMace).toBeDisabled()
  await expect(settings.getByRole('link', { name: 'Academic Software License (ASL)' })).toHaveAttribute(
    'href',
    'https://github.com/gabor1/ASL',
  )
  await settings.getByRole('checkbox', { name: /I accept the model’s/ }).check()
  await expect(installMace).toBeEnabled()
  await page.keyboard.press('Escape')

  // Refine geometry… on the node's menu.
  await page.locator('.react-flow__node').filter({ hasText: 'water' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “water”' })
  await expect(refine.getByLabel('Charge')).toHaveValue('0')
  await expect(refine.getByLabel('Multiplicity')).toHaveValue('1')
  // The DFT methods come with a time estimate for the node's atoms.
  await expect(refine.getByLabel('Method', { exact: true }).locator('option', { hasText: /^B97-3c · about/ })).toHaveCount(1)
  await expect(refine.getByLabel('Method', { exact: true }).locator('option', { hasText: /^r2SCAN-3c · about/ })).toHaveCount(1)
  await refine.getByLabel('Method', { exact: true }).selectOption('stub')
  // Constraints: a frozen atom and a distance held at a target; a bad atom number is refused.
  await refine.getByLabel('Frozen atoms').fill('1')
  await refine.getByRole('button', { name: 'Hold a distance, angle or dihedral' }).click()
  const hold = refine.getByRole('group', { name: 'Held coordinate 1' })
  await hold.getByLabel('Atoms').fill('1 9')
  await expect(refine.getByRole('alert')).toHaveText('Atoms are numbered 1 to 3')
  await expect(refine.getByRole('button', { name: 'Start' })).toBeDisabled()
  await hold.getByLabel('Atoms').fill('1 2')
  await expect(hold.getByLabel('Target')).toHaveAttribute('placeholder', '0.958 Å')
  await hold.getByLabel('Target').fill('1.0')
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)
  await expect(page.getByText(/Refining “water” with stub on this computer/)).toBeVisible()

  // It finishes and is imported by itself: the node gets its optimization.
  await expect(page.getByText(/The stub refine of “water” is done and imported onto it/)).toBeVisible({ timeout: 60_000 })
  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const jobs = page.getByRole('dialog', { name: 'Local jobs' })
  const row = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText('water')
  await expect(row).toContainText('Converged, imported')
  await expect(row).toContainText('ΔE')
  await expect(row).toContainText('with constraints')
  await row.getByRole('button', { name: 'Show node' }).click()
  await expect(page.getByLabel('Node inspector').getByRole('heading', { name: 'water' })).toBeVisible()
  const onNode = await (await page.request.get(`/api/nodes/${ids.water}/calculations`)).json()
  expect(onNode).toHaveLength(1)
  expect(onNode[0].program).toBe('stub')
  expect(onNode[0].constraints).toEqual(['1 frozen atom', 'constrained B(1,2)'])

  // A second refine is cancelled from the list while it runs.
  const started = await page.request.post('/api/local/jobs', { data: { node_id: ids.second, method: 'stub' } })
  expect(started.ok()).toBeTruthy()
  await page.getByRole('button', { name: /^Local jobs/ }).click()
  await expect(page.getByRole('button', { name: 'Local jobs · 1 running' })).toBeVisible()
  const running = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(running).toContainText('second')
  await running.getByRole('button', { name: 'Cancel' }).click()
  await expect(running).toContainText('Cancelled')
  await expect(page.getByRole('button', { name: 'Local jobs', exact: true })).toBeVisible()
})

// T-UI-89, D220: a local job is followed in the Inspect window while it runs: its steps so far in
// 3D with their energies and convergence criteria, read again every 5 s until the job ends.
test('a running local job is inspected as it runs', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local inspect')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local inspect')
  const node = await page.request.post('/api/nodes', { data: { label: 'water', xyz: WATER } })
  expect(node.ok()).toBeTruthy()
  // The test method waits 0.15 s per energy by default (playwright.config.ts); this job asks for
  // 1 s, so it is still running when the list and Inspect read it (every 3 s and 5 s).
  const started = await page.request.post('/api/local/jobs', {
    data: { node_id: (await node.json()).id, method: 'stub', stub_delay_s: 1 },
  })
  expect(started.ok()).toBeTruthy()
  await page.reload()

  await page.getByRole('button', { name: 'Local jobs · 1 running' }).click()
  const jobs = page.getByRole('dialog', { name: 'Local jobs' })
  const row = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText(/Running, step [2-9]/, { timeout: 30_000 })
  await row.getByRole('button', { name: 'Inspect' }).click()

  const window = page.getByRole('dialog', { name: 'Inspect water · stub' })
  await expect(window.getByLabel('Job status')).toContainText('Running')
  await expect(window.getByRole('checkbox', { name: 'Every 5 s' })).toBeChecked()
  await expect(window.getByRole('button', { name: 'Import this file' })).toHaveCount(0)
  const shown = window.getByLabel('Structure shown')
  await expect(shown).toContainText(/Structure (\d+) of \1/)
  const before = Number((await shown.textContent())!.match(/of (\d+)/)![1])
  // The criteria geomeTRIC judged the step by, against its thresholds.
  const criteria = window.getByRole('table', { name: 'Convergence criteria' })
  await expect(criteria).toContainText('RMS gradient')
  await expect(criteria).toContainText('Maximum displacement')

  // Read again by itself: more steps, and once the job ends, its result and no more reading.
  await expect(window.getByLabel('Job status')).toContainText('Converged', { timeout: 60_000 })
  const after = Number((await shown.textContent())!.match(/of (\d+)/)![1])
  expect(after).toBeGreaterThan(before)
  await expect(window.getByRole('checkbox', { name: 'Every 5 s' })).not.toBeChecked()
  await expect(window.getByRole('table', { name: 'Job steps' })).toContainText('✓')
  await window.getByRole('button', { name: 'Close' }).click()
  await expect(jobs).toBeVisible()
})

// T-UI-90, D220: a running 2D grid scan is inspected point by point: the map fills in as its
// points converge, the ones not run yet left empty.
test('a running grid scan fills in its map in the Inspect window', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Grid inspect')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Grid inspect')
  const node = await page.request.post('/api/nodes', { data: { label: 'w', xyz: WATER } })
  const oh = { kind: 'distance', atoms: [0, 1], start: 0.9, end: 1.2, points: 3 }
  const scan = { grid: true, points: 6, coordinates: [oh, { ...oh, atoms: [0, 2], points: 2 }] }
  const started = await page.request.post('/api/local/jobs', {
    data: { node_id: (await node.json()).id, method: 'stub', scan, stub_delay_s: 1 }, // see above
  })
  expect(started.ok()).toBeTruthy()
  await page.reload()

  await page.getByRole('button', { name: 'Local jobs · 1 running' }).click()
  const row = page.getByRole('dialog', { name: 'Local jobs' }).getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText(/Running, point [2-5] of 6/, { timeout: 60_000 })
  await row.getByRole('button', { name: 'Inspect' }).click()
  const window = page.getByRole('dialog', { name: 'Inspect w · stub' })
  const map = window.getByRole('figure', { name: 'Energy surface' })
  await expect(map).toBeVisible()
  await expect(map.getByRole('button', { name: /^Point 1: .*above the lowest/ })).toHaveCount(1)
  await expect(map.getByRole('button', { name: /^Point 6: .*not run yet/ })).toHaveCount(1)
  await expect(window.getByLabel('Structure shown')).toContainText(/scan point \d of 6/)
  await expect(window.getByLabel('Job status')).toContainText('Converged', { timeout: 90_000 })
  await expect(map.getByRole('button', { name: /not run yet/ })).toHaveCount(0)
  await expect(map.getByRole('button', { name: /above the lowest/ })).toHaveCount(6)
  // A cell shows its point's structure.
  await map.getByRole('button', { name: /^Point 4:/ }).click()
  await expect(window.getByLabel('Structure shown')).toContainText('scan point 4 of 6')
})

// T-UI-84, D214: an ONIOM refine suggests its DFT core from the metal, shows its size and link
// hydrogens, refuses a core that cuts a bond to the metal, and runs with the core chosen.
const BUTYL = [
  '16',
  'butyl',
  'Pd 0 0 0',
  'Cl 0 2.3 0',
  'Cl 0 -2.3 0',
  'C 2.05 0 0',
  'C 3.30 0.88 0',
  'C 4.55 0 0',
  'C 5.80 0.88 0',
  'H 2.05 -0.63 0.89',
  'H 2.05 -0.63 -0.89',
  'H 3.30 1.51 0.89',
  'H 3.30 1.51 -0.89',
  'H 4.55 -0.63 0.89',
  'H 4.55 -0.63 -0.89',
  'H 5.80 1.51 0.89',
  'H 5.80 1.51 -0.89',
  'H 6.83 0.52 0',
  '',
].join('\n')

test('an ONIOM refine starts from a suggested DFT core that can be changed', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local ONIOM')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local ONIOM')
  const created = await page.request.post('/api/nodes', { data: { label: 'butyl', xyz: BUTYL, charge: -1 } })
  expect(created.ok()).toBeTruthy()
  const id = (await created.json()).id
  await page.reload()

  await page.locator('.react-flow__node').filter({ hasText: 'butyl' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “butyl”' })
  await expect(refine.getByLabel('Method', { exact: true }).locator('option', { hasText: /^ONIOM\(r2SCAN-3c:GFN2-xTB\) · about/ })).toHaveCount(1)
  // A143: a structure with a metal starts on Quick DFT.
  await expect(refine.getByLabel('Method', { exact: true })).toHaveValue('oniom')
  await expect(refine.getByRole('group', { name: 'DFT core' })).toBeVisible()
  await refine.getByLabel('Method', { exact: true }).selectOption('oniom-stub')
  const core = refine.getByRole('group', { name: 'DFT core' })
  await expect(core.getByLabel('Core atoms')).toHaveValue('1-6, 8-13')
  await expect(core.getByLabel('Core size')).toHaveText('12 of 16 atoms and 1 link hydrogen in r2SCAN-3c; GFN2-xTB for the whole molecule.')
  await expect(core.getByTestId('viewer3d')).toBeVisible()

  // Leaving a chlorine out cuts its bond to the palladium: refused.
  await core.getByLabel('Core atoms').fill('1, 2, 4-6, 8-13')
  await expect(core.getByRole('alert').filter({ hasText: 'to a metal' })).toHaveCount(1)
  await expect(refine.getByRole('button', { name: 'Start' })).toBeDisabled()
  await core.getByLabel('Core atoms').fill('1-6, 8-13')
  await expect(core.getByLabel('Core size')).toBeVisible()
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)
  await expect(page.getByText(/The ONIOM\(stub:stub-low\), 12-atom core refine of “butyl” is done/)).toBeVisible({ timeout: 60_000 })
  const calcs = await (await page.request.get(`/api/nodes/${id}/calculations`)).json()
  expect(calcs).toHaveLength(1)
  expect(JSON.stringify(calcs[0])).toContain('12-atom core')
})
