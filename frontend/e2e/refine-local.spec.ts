import { expect, test } from '@playwright/test'
import { E2E_DIR, canvasNode, newInvestigation, startPage } from './helpers.ts'
import { WATER } from './local-jobs-helpers.ts'

// The rest of the local-jobs tests (T-UI-85 onwards; the first ones are in local-jobs.spec.ts),
// a file of their own, named to sort into the second shard, so that CI's two shards of the UI tests are about equally long.

// T-UI-85, D215: a TS search from Refine geometry, with reacting atoms; the result's check of
// its imaginary mode is told when it is imported and shown under Local jobs.
// T-UI-86, D217: a cheap method's search starts from its own Hessian and ends with frequencies
// at that level (on by default), and the checked imaginary mode can be animated there.
test('a transition state search on this computer checks its imaginary mode', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local TS')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local TS')
  expect((await page.request.post('/api/nodes', { data: { label: 'saddle', xyz: WATER } })).ok()).toBeTruthy()
  await page.reload()

  await page.locator('.react-flow__node').filter({ hasText: 'saddle' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “saddle”' })
  await refine.getByLabel('Method', { exact: true }).selectOption('stub-saddle')
  await expect(refine.getByLabel('Reacting atoms')).toHaveCount(0)
  await refine.getByLabel('Search for a transition state').check()
  await expect(refine.getByText(/starting from a stub-saddle Hessian/)).toBeVisible()
  await expect(refine.getByLabel('Frequencies at the result')).toBeChecked()
  await refine.getByLabel('Reacting atoms').fill('1 7')
  await expect(refine.getByRole('alert')).toHaveText('Reacting atoms are numbered 1 to 3')
  await expect(refine.getByRole('button', { name: 'Start' })).toBeDisabled()
  await refine.getByLabel('Reacting atoms').fill('1 2')
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)
  await expect(page.getByText(/The stub-saddle TS search of “saddle” is done and imported .* stub-saddle check: one imaginary frequency \(-?\d+ cm⁻¹\), on the reacting atoms\./)).toBeVisible({
    timeout: 60_000,
  })
  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const row = page.getByRole('dialog', { name: 'Local jobs' }).getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText('TS search')
  await expect(row.getByLabel('TS check')).toContainText('on the reacting atoms')
  await expect(row.getByLabel('Frequencies')).toContainText('stub-saddle frequencies at the result (1 imaginary)')
  await row.getByRole('button', { name: 'Show mode' }).click()
  await expect(page.getByLabel('Imaginary mode').locator('canvas').first()).toBeVisible()
  await page.getByRole('button', { name: 'Hide mode' }).click()
  await expect(page.getByLabel('Imaginary mode')).toHaveCount(0)
  const nodes = await (await page.request.get('/api/nodes')).json()
  const saddle = nodes.find((n: { label: string }) => n.label === 'saddle')
  const calcs = await (await page.request.get(`/api/nodes/${saddle.id}/calculations`)).json()
  expect(calcs.map((c: { type: string }) => c.type)).toContain('frequency')
})

// T-UI-87, D218: a relaxed scan from Refine geometry, two coordinates driven together; it is
// imported as a node of its own beside the start node.
test('a relaxed scan on this computer comes in as a scan node', async ({ page }) => {
  test.slow()
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local scan')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local scan')
  expect((await page.request.post('/api/nodes', { data: { label: 'start', xyz: WATER } })).ok()).toBeTruthy()
  await page.reload()

  await page.locator('.react-flow__node').filter({ hasText: 'start' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “start”' })
  await refine.getByLabel('Method', { exact: true }).selectOption('stub')
  await refine.getByLabel('Relaxed scan').check()
  await expect(refine.getByLabel('Search for a transition state')).toBeDisabled()
  const first = refine.getByRole('group', { name: 'Scanned coordinate 1' })
  await first.getByLabel('Scan atoms').fill('1 2')
  await expect(first.getByLabel('Scan from')).toHaveAttribute('placeholder', /^\d\.\d{3} Å$/)
  await expect(refine.getByRole('alert')).toHaveText('Scan of 1 2: give the value to scan to')
  await expect(refine.getByRole('button', { name: 'Start' })).toBeDisabled()
  await first.getByLabel('Scan to').fill('1.2')
  await refine.getByRole('button', { name: 'Scan another coordinate with it' }).click()
  const second = refine.getByRole('group', { name: 'Scanned coordinate 2' })
  await second.getByLabel('Scan atoms').fill('1 3')
  await second.getByLabel('Scan from').fill('1.1')
  await second.getByLabel('Scan to').fill('0.9')
  await refine.getByLabel('Scan points').fill('4')
  await expect(refine.getByText(/imported as a node of its own beside this one/)).toBeVisible()
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)
  await expect(page.getByText(/The stub scan of “start” is done and imported as a node of its own beside it .* 4 of 4 points converged/)).toBeVisible({
    timeout: 60_000,
  })
  await expect(page.locator('.react-flow__node').filter({ hasText: 'start scan B(1,2)+B(1,3)' })).toBeVisible()
  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const row = page.getByRole('dialog', { name: 'Local jobs' }).getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText('scan of 2 coordinates, 4 points')
  await expect(row.getByLabel('Scan')).toContainText('4 of 4 points converged')
})

// T-UI-88, D219: a 2D grid scan of water's two O–H bonds; it comes in as a node whose step
// movie shows the energy surface, and a cell shows its point.
test('a 2D grid scan shows its energy surface', async ({ page }) => {
  // The UI tests run the stub engine with a 0.15 s sleep per energy (CHEMBOOK3D_LOCAL_STUB_DELAY in
  // playwright.config.ts), and the 9 points of this grid take about 50 energies.
  test.setTimeout(180_000)
  await startPage(page)
  await page.getByRole('button', { name: /^New/ }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('list', { name: 'Folders' })).toBeVisible()
  await dialog.getByLabel('Folder path').fill(E2E_DIR)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await dialog.getByLabel('Investigation name').fill('Local grid')
  await dialog.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.investigation')).toHaveText('Local grid')
  expect((await page.request.post('/api/nodes', { data: { label: 'start', xyz: WATER } })).ok()).toBeTruthy()
  await page.reload()

  await page.locator('.react-flow__node').filter({ hasText: 'start' }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “start”' })
  await refine.getByLabel('Method', { exact: true }).selectOption('stub')
  await refine.getByLabel('Relaxed scan').check()
  await refine.getByLabel('2D grid').check()
  await expect(refine.getByRole('group', { name: /^Scanned coordinate/ })).toHaveCount(2)
  await expect(refine.getByRole('button', { name: 'Scan another coordinate with it' })).toHaveCount(0)
  const first = refine.getByRole('group', { name: 'Scanned coordinate 1' })
  await first.getByLabel('Scan atoms').fill('1 2')
  await first.getByLabel('Scan from').fill('0.9')
  await first.getByLabel('Scan to').fill('1.2')
  await first.getByLabel('Grid points').fill('3')
  const second = refine.getByRole('group', { name: 'Scanned coordinate 2' })
  await second.getByLabel('Scan atoms').fill('1 3')
  await second.getByLabel('Scan from').fill('0.9')
  await second.getByLabel('Scan to').fill('1.2')
  await second.getByLabel('Grid points').fill('31')
  await expect(refine.getByRole('alert')).toContainText('2 to 30 points')
  await second.getByLabel('Grid points').fill('3')
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)
  await expect(page.getByText(/The stub grid scan of “start” is done .* 9 of 9 points converged/)).toBeVisible({ timeout: 120_000 })

  await page.locator('.react-flow__node').filter({ hasText: 'start grid B(1,2) × B(1,3)' }).click()
  const movie = page.getByLabel('Node inspector').getByLabel('Optimization steps')
  await movie.getByLabel('Steps of').selectOption({ index: 1 })
  const surface = movie.getByRole('figure', { name: 'Energy surface' })
  await expect(surface).toBeVisible()
  await expect(surface.getByRole('button', { name: /^Point \d+:/ })).toHaveCount(9)
  await surface.getByRole('button', { name: /^Point 1: B\(1,2\) 0\.90 Å, B\(1,3\) 0\.90 Å/ }).click()
  await expect(movie.locator('.surface-current')).toHaveCount(1)
  await expect(movie.getByRole('button', { name: 'Open in Scan editor' })).toHaveCount(0)
})

// T-UI-106, D238: a TS guess between two structures joined by an edge, from the selection panel:
// the dialog shows the match and the bond that changes, and asks for MACE-OMOL-0 when it is not
// installed (the run itself is the backend's test, T-LOC-35).
const STRETCHED = '3\nstretched\nO 0.000000 0.000000 0.117300\nH 0.000000 2.100000 -1.000000\nH 0.000000 -0.757200 -0.469200\n'

test('a TS guess between two minima is planned from the selection panel', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Local TS guess')
  const ids: string[] = []
  for (const [label, xyz, x] of [
    ['bound', WATER, 0],
    ['apart', STRETCHED, 400],
  ] as const) {
    const response = await page.request.post('/api/nodes', { data: { label, xyz, pos_x: x, pos_y: 100, charge: 0, multiplicity: 1 } })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  expect((await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })).ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'apart').click()
  await canvasNode(page, 'bound').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'TS guess on this computer…' }).click()

  const dialog = page.getByRole('dialog', { name: 'TS guess on this computer' })
  // The edge runs from bound to apart, whatever the order of selection.
  await expect(dialog.getByLabel('TS guess plan')).toContainText('From “bound” to “apart”')
  await expect(dialog.getByLabel('Match summary')).toContainText('1 bond breaks')
  await expect(dialog.getByLabel('Reacting atoms')).toContainText('O1–H2 (breaks)')
  // T-UI-107, D239: the PBE correction is offered and off unless ticked.
  await expect(dialog.getByRole('checkbox', { name: 'Correct the saddle with PBE single points' })).not.toBeChecked()
  // MACE-OMOL-0 is not installed here: Start waits for it, and Settings is one click away.
  await expect(dialog.getByRole('button', { name: 'Start' })).toBeDisabled()
  await dialog.getByRole('button', { name: 'Install it in Settings' }).click()
  await expect(page.getByRole('dialog', { name: 'Settings' }).getByLabel('MACE status')).toHaveText('Not installed')
})

// T-UI-121, D297, D318b: the Scan path dialog says which coordinates are driven (here the bond that
// breaks), takes the points with an estimate, and greys MACE-OMOL-0 with its reason when it is not
// installed (the run itself is the backend's test, T-LOC-61, T-LOC-62).
test('a scan path on this computer is planned in the Scan path dialog', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Local scan path')
  const ids: string[] = []
  for (const [label, xyz, x] of [
    ['bound', WATER, 0],
    ['apart', STRETCHED, 400],
  ] as const) {
    const response = await page.request.post('/api/nodes', { data: { label, xyz, pos_x: x, pos_y: 100, charge: 0, multiplicity: 1 } })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  expect((await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })).ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'bound').click()
  await canvasNode(page, 'apart').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  const method = dialog.getByLabel('Method')
  await expect(dialog.getByRole('radiogroup', { name: 'Run with' })).toHaveCount(0)
  await expect(dialog.getByLabel('Scan path plan')).toContainText('on this computer')
  await expect(dialog.getByLabel('Driven on this computer')).toContainText('distance O1–H2 0.958 Å → 2.379 Å')
  await expect(dialog.getByLabel('Solvent')).toHaveCount(0)
  await expect(dialog.getByLabel('Points')).toHaveValue('15')
  await dialog.getByLabel('Points').fill('1')
  await expect(dialog.getByLabel('Scan path estimate')).toHaveText('Give 2 to 100 points.')
  await dialog.getByLabel('Points').fill('12')
  await expect(dialog.getByLabel('Scan path estimate')).toContainText('A relaxed scan of 12 points a stage')
  // MACE-OMOL-0 is not installed here: it is greyed with its reason, and Settings is one click away.
  const mace = method.locator('option', { hasText: 'MACE-OMOL-0' })
  await expect(mace).toBeDisabled()
  await expect(mace).toHaveAttribute('title', /MACE-OMOL-0 is not installed/)
  await expect(page.getByRole('dialog', { name: 'Scan path' }).getByRole('button', { name: 'Start' })).toBeEnabled()
})

// T-UI-109, D242: a TS guess's calculation keeps the check of its saddle, a Hessian of the reacting
// region only: its record says so and that no ZPE or G comes from it, and the 3D view animates its
// mode. The result is written here as the worker writes it (the run is T-LOC-35's).
const GUESS = {
  format: 'chembook3d-local-result',
  program: 'MACE',
  method: 'mace-omol',
  level: 'MACE MACE-OMOL-0',
  state: 'converged',
  transition: true,
  charge: 0,
  multiplicity: 1,
  elements: ['O', 'H', 'H'],
  frames: [
    [
      [0, 0, 0.1173],
      [0, 1.4, -0.7],
      [0, -0.7572, -0.4692],
    ],
  ],
  energies: [-76.3],
  energy: -76.3,
  ts_guess: {
    mode_check: {
      imaginary: [-202.4],
      lowest: [-202.4, 310.2, 905.6],
      region: [0, 1, 2],
      partial: true,
      on_reacting: true,
      mode: [
        [0, -0.1, 0.05],
        [0, 0.98, -0.1],
        [0, 0.02, 0.01],
      ],
    },
  },
}

test("a TS guess's mode check stays on its calculation", async ({ page }) => {
  await newInvestigation(page, 'Mode check')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles({ name: 'ts-guess.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(GUESS, null, 1)) })
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  const inspector = page.getByLabel('Node inspector')
  await inspector.getByLabel('Calculations').getByRole('button').first().click()
  await expect(inspector.getByLabel('Mode check')).toHaveText(
    'MACE MACE-OMOL-0 a Hessian of 3 atoms around the reacting ones, the rest held: one imaginary mode (202i cm⁻¹), on the bonds that change. A check of the guess only, so no ZPE or G comes from it. Its mode is under Vibrations in 3D.',
  )
  const modes = inspector.getByLabel('Animate mode')
  await expect(modes.locator('option')).toHaveText(['No animation', 'Mode 1: 202.4i cm⁻¹'])
  await modes.selectOption({ index: 1 })
  await expect(inspector.getByTestId('viewer3d').locator('canvas')).toBeVisible()
  await expect(inspector.getByRole('alert')).toHaveCount(0)
})

// T-UI-108, D240: single points on this computer, from the node's menu and for several nodes from
// the selection panel; each comes back as a single-point calculation on its node.
test('single points on this computer are added to their nodes', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Local single points')
  for (const [label, x] of [
    ['first', 0],
    ['second', 400],
  ] as const) {
    const response = await page.request.post('/api/nodes', { data: { label, xyz: WATER, pos_x: x, pos_y: 100, charge: 0, multiplicity: 1 } })
    expect(response.ok()).toBeTruthy()
  }
  await page.reload()

  await canvasNode(page, 'first').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Single point on this computer…' }).click()
  const one = page.getByRole('dialog', { name: 'Single point of “first”' })
  // The default level is PBE-D3M(BJ)/def2-TZVP, with an estimate for the node's atoms.
  await expect(one.getByLabel('Level', { exact: true })).toHaveValue('pbe-tzvp')
  await expect(one.getByLabel('Level', { exact: true }).locator('option', { hasText: /^r2SCAN-3c · about/ })).toHaveCount(1)
  await one.getByLabel('Level', { exact: true }).selectOption('r2scan-3c')
  await expect(one.getByLabel('Level help')).toContainText('Lost the barrier')
  await expect(one.getByLabel('Structures')).toContainText('first · 3 atoms · charge 0, multiplicity 1')
  await one.getByRole('button', { name: 'Cancel' }).click()

  await canvasNode(page, 'first').click()
  await canvasNode(page, 'second').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Single points on this computer…' }).click()
  const both = page.getByRole('dialog', { name: 'Single points of 2 structures' })
  await both.getByLabel('Level', { exact: true }).selectOption('stub')
  await expect(both.getByLabel('Estimate')).toContainText('in all, one after another')
  await both.getByRole('button', { name: 'Start 2' }).click()
  await expect(both).toHaveCount(0)
  await expect(page.getByText(/2 single points with stub-sp\/def2-SVP started on this computer/)).toBeVisible()

  // Both finish and are added to their nodes by themselves.
  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const rows = page.getByRole('dialog', { name: 'Local jobs' }).getByRole('table', { name: 'Local jobs' })
  await expect(rows.getByText('Done, imported')).toHaveCount(2, { timeout: 60_000 })
  await expect(rows.getByText(/single point/).first()).toBeVisible()
})

// T-UI-128, D318, FR-LOC-26: Conformer search (CREST)… on a node, with the stand-in crest. On
// Linux This computer runs it as a local job whose ensemble Local jobs opens in the CREST import
// preview; with Windows' tools status (the plan's answer changed here) This computer is greyed
// with the reason and the cloud session is the other choice. The Scan path half of T-UI-128 is in
// scan-path.spec.ts.
test('a conformer search runs on this computer and opens its ensemble in the import preview', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Local conformer search')
  const response = await page.request.post('/api/nodes', {
    data: { label: 'water', xyz: WATER, pos_x: 100, pos_y: 100, charge: 0, multiplicity: 1 },
  })
  expect(response.ok()).toBeTruthy()
  await page.reload()

  // The inspector's ⋯ menu offers it too
  await canvasNode(page, 'water').click()
  await page.getByLabel('Node inspector').getByRole('button', { name: 'More node actions' }).click()
  await page.getByRole('menuitem', { name: 'Conformer search (CREST)…' }).click()
  let dialog = page.getByRole('dialog', { name: 'Conformer search of “water”' })
  if (process.platform !== 'win32') {
    // Linux: This computer is available; g-xTB is greyed until it is installed; the solvent,
    // charge and multiplicity are shown
    await expect(dialog.getByRole('radio', { name: /^GFN2-xTB/ })).toBeChecked()
    await expect(dialog.getByRole('radio', { name: /^g-xTB/ })).toBeDisabled()
    await expect(dialog.getByRole('radiogroup', { name: 'Level' })).toContainText('g-xTB is not installed')
    await expect(dialog.getByLabel('Solvent')).toContainText('none (gas phase)')
    await expect(dialog.getByLabel('Charge and multiplicity')).toContainText('Charge 0, multiplicity 1')
    await expect(dialog.getByRole('radio', { name: /^This computer/ })).toBeChecked()
    await expect(dialog.getByRole('radio', { name: /^Claude Code cloud session/ })).toBeDisabled() // not linked
    await expect(dialog.getByLabel('Energy window')).toHaveValue('6')
    await dialog.getByLabel('Energy window').fill('4')
    await dialog.getByRole('button', { name: 'Start' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.getByText(/conformer search of “water” started on this computer/)).toBeVisible()

    await page.getByRole('button', { name: /^Local jobs/ }).click()
    const jobs = page.getByRole('dialog', { name: 'Local jobs' })
    const row = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row', { name: /water/ })
    // Done, and not imported by itself: it offers the ensemble
    await expect(row.getByLabel('Conformer search')).toContainText('3 conformers within the window', { timeout: 60_000 })
    await expect(row).toContainText('Done')
    await row.getByRole('button', { name: 'Open ensemble' }).click()
    const preview = page.getByRole('dialog', { name: /Import/ })
    await expect(preview).toContainText('Creates a group with one node per ticked conformer (3 of 3')
    await expect(preview.getByLabel('Method')).toHaveValue('GFN2-xTB')
    await preview.getByRole('button', { name: 'Cancel' }).click()
  } else {
    // Native Windows: the real plan already greys This computer; close it for the stand-in below
    await expect(dialog.getByRole('radio', { name: /^This computer/ })).toBeDisabled()
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
  }

  // Windows' tools status: This computer is greyed with the reason, the cloud is the choice left
  await page.route('**/api/conformer-search/plan*', async (route) => {
    const plan = await (await route.fetch()).json()
    const reason = 'CREST does not run on native Windows. Run Chembook inside WSL, or use the Claude Code cloud session.'
    plan.where = [
      { ...plan.where[0], available: false, reason },
      { value: 'cloud', label: 'Claude Code cloud session', available: true, reason: null },
    ]
    plan.levels = plan.levels.map((l: object) => ({ ...l, local_available: false, local_reason: reason }))
    await route.fulfill({ json: plan })
  })
  await canvasNode(page, 'water').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Conformer search (CREST)…' }).click()
  dialog = page.getByRole('dialog', { name: 'Conformer search of “water”' })
  await expect(dialog.getByRole('radio', { name: /^This computer/ })).toBeDisabled()
  await expect(dialog.getByRole('radiogroup', { name: 'Where' })).toContainText('Run Chembook inside WSL')
  await expect(dialog.getByRole('radio', { name: /^Claude Code cloud session/ })).toBeChecked()
  await expect(dialog.getByRole('button', { name: 'Start' })).toBeEnabled()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
})

// T-UI-112, D258: Refine geometry starts from a pasted structure instead of the node's
// coordinates; a structure with the atoms in another order is refused in the dialog.
test('a refine starts from a pasted structure', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Local start structure')
  const made = await page.request.post('/api/nodes', { data: { label: 'water', xyz: WATER, charge: 0, multiplicity: 1 } })
  expect(made.ok()).toBeTruthy()
  const id = (await made.json()).id
  await page.reload()

  await canvasNode(page, 'water').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “water”' })
  await refine.getByLabel('Method', { exact: true }).selectOption('stub')
  await expect(refine.getByLabel('Start from')).toHaveValue('node')
  await refine.getByLabel('Start from').selectOption('xyz')
  await refine.getByLabel('Start structure').fill('H 0 0.75 -0.47\nO 0 0 0.12\nH 0 -0.75 -0.47\n')
  await expect(refine.getByRole('alert')).toHaveText(/Atom 1 is H; in this node it is O/)
  await expect(refine.getByRole('button', { name: 'Start' })).toBeDisabled()
  await refine.getByLabel('Start structure').fill('O 0 0 0.15\nH 0 0.80 -0.45\nH 0 -0.70 -0.50\n')
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(refine).toHaveCount(0)

  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const row = page.getByRole('dialog', { name: 'Local jobs' }).getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText('from a structure')
  await expect(row).toContainText('Converged, imported', { timeout: 60_000 })
  const jobs = await (await page.request.get('/api/local/jobs')).json()
  expect(jobs[0].start).toEqual({ from: 'structure', label: 'XYZ text' })
  const calculations = await (await page.request.get(`/api/nodes/${id}/calculations`)).json()
  expect(calculations).toHaveLength(1)
})

// T-UI-113, D259: a calculation is removed from its record after a confirm that lists the
// calculations sitting on it, which go with it.
test('a calculation is removed with those sitting on it', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Remove a calculation')
  const made = await page.request.post('/api/nodes', { data: { label: 'water', xyz: WATER, charge: 0, multiplicity: 1 } })
  const id = (await made.json()).id
  const started = await page.request.post('/api/local/jobs', { data: { node_id: id, method: 'stub', frequencies: true } })
  expect(started.ok()).toBeTruthy()
  const job = (await started.json()).id
  await expect
    .poll(async () => (await (await page.request.get(`/api/local/jobs/${job}`)).json()).status, { timeout: 60_000 })
    .toBe('converged')
  expect((await page.request.post(`/api/local/jobs/${job}/import`)).ok()).toBeTruthy()
  await page.reload()

  await canvasNode(page, 'water').click()
  const list = page.getByLabel('Node inspector').getByRole('list', { name: 'Calculations' })
  await expect(list.getByRole('listitem')).toHaveCount(2)
  await list.getByRole('button', { name: /^Optimization/ }).click()
  await list.getByRole('button', { name: 'Remove…' }).click()
  const confirm = page.getByRole('dialog', { name: 'Remove calculation?' })
  const removed = confirm.getByRole('list', { name: 'Calculations removed' }).getByRole('listitem')
  await expect(removed).toHaveCount(2)
  await expect(removed.nth(0)).toContainText('the optimization at')
  await expect(removed.nth(1)).toContainText('the frequency at')
  await expect(confirm).toContainText('so its copy goes too')
  await confirm.getByRole('button', { name: 'Remove', exact: true }).click()
  await expect(confirm).toHaveCount(0)
  await expect(page.getByLabel('Node inspector').getByText('No calculations yet.')).toBeVisible()
  const history = await (await page.request.get('/api/history', { params: { record_id: id } })).json()
  expect(history.some((e: { action: string }) => e.action === 'remove_calculations')).toBeTruthy()
})

// T-UI-114, D260: a refine started with "offer to replace" whose result ends elsewhere at the
// node's level waits in Local jobs; Replace… lists what goes and moves the node's coordinates.
test('a local result replaces the node’s geometry at its level after a confirm', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Replace a geometry')
  expect((await page.request.put('/api/settings', { data: { geometry_tolerance: 1e-5 } })).ok()).toBeTruthy()
  const made = await page.request.post('/api/nodes', { data: { label: 'water', xyz: WATER, charge: 0, multiplicity: 1 } })
  const id = (await made.json()).id
  const first = (await (await page.request.post('/api/local/jobs', { data: { node_id: id, method: 'stub' } })).json()).id
  await expect
    .poll(async () => (await (await page.request.get(`/api/local/jobs/${first}`)).json()).status, { timeout: 60_000 })
    .toBe('converged')
  expect((await page.request.post(`/api/local/jobs/${first}/import`)).ok()).toBeTruthy()
  const before = (await (await page.request.get(`/api/nodes/${id}`)).json()).xyz
  await page.reload()

  await canvasNode(page, 'water').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Refine geometry…' }).click()
  const refine = page.getByRole('dialog', { name: 'Refine geometry of “water”' })
  await refine.getByLabel('Method', { exact: true }).selectOption('stub')
  await refine.getByLabel('Start from').selectOption('xyz')
  await refine.getByLabel('Start structure').fill('O 0 0 0.30\nH 0 0.90 -0.40\nH 0 -0.60 -0.60\n')
  await refine.getByLabel('Offer to replace the geometry at this level').check()
  await refine.getByRole('button', { name: 'Start' }).click()
  await expect(page.getByText(/choose in Local jobs/)).toBeVisible({ timeout: 60_000 })

  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const jobs = page.getByRole('dialog', { name: 'Local jobs' })
  const row = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row.getByLabel('Replace or derive')).toContainText('which “water” already has')
  await row.getByRole('button', { name: 'Replace…' }).click()
  const confirm = page.getByRole('dialog', { name: /^Replace the .* geometry\?$/ })
  await expect(confirm.getByRole('list', { name: 'Calculations replaced' }).getByRole('listitem')).toHaveCount(1)
  await expect(confirm).toContainText('The node’s coordinates move to the result.')
  await confirm.getByRole('button', { name: 'Replace', exact: true }).click()
  await expect(confirm).toHaveCount(0)
  await expect(row).toContainText('Converged, imported')
  const after = await (await page.request.get(`/api/nodes/${id}`)).json()
  expect(after.xyz).not.toEqual(before)
  const calculations = await (await page.request.get(`/api/nodes/${id}/calculations`)).json()
  expect(calculations).toHaveLength(1)
})

// T-UI-115, D261: a minimum's local frequency job with an imaginary mode offers Fix imaginary
// mode; the job's tries show in Local jobs, and Replace swaps in the result.
test('an imaginary mode of a minimum is fixed by a local job', async ({ page }) => {
  test.slow()
  await newInvestigation(page, 'Fix an imaginary mode')
  const made = await page.request.post('/api/nodes', { data: { label: 'water', xyz: WATER, charge: 0, multiplicity: 1 } })
  const id = (await made.json()).id
  const search = await page.request.post('/api/local/jobs', { data: { node_id: id, method: 'stub-saddle', transition: true } })
  const first = (await search.json()).id
  await expect
    .poll(async () => (await (await page.request.get(`/api/local/jobs/${first}`)).json()).status, { timeout: 60_000 })
    .toBe('converged')
  expect((await page.request.post(`/api/local/jobs/${first}/import`)).ok()).toBeTruthy()
  expect((await page.request.patch(`/api/nodes/${id}`, { data: { role: 'minimum' } })).ok()).toBeTruthy()
  await page.reload()

  await canvasNode(page, 'water').click()
  const list = page.getByLabel('Node inspector').getByRole('list', { name: 'Calculations' })
  await list.getByRole('button', { name: /^Frequency/ }).click()
  await list.getByRole('button', { name: 'Fix imaginary mode' }).click()
  await expect(page.getByText(/Fixing the imaginary mode of “water”/)).toBeVisible()
  await expect(page.getByText(/choose in Local jobs/)).toBeVisible({ timeout: 60_000 })

  await page.getByRole('button', { name: /^Local jobs/ }).click()
  const jobs = page.getByRole('dialog', { name: 'Local jobs' })
  const row = jobs.getByRole('table', { name: 'Local jobs' }).getByRole('row').nth(1)
  await expect(row).toContainText(/fix the \d+i cm⁻¹ mode/)
  await expect(row.getByLabel('Fix imaginary mode')).toContainText('Tried +0.1 Å: no imaginary mode; -0.1 Å: no imaginary mode.')
  await expect(row.getByLabel('Fix imaginary mode')).toContainText('the lowest without an imaginary mode')
  await row.getByRole('button', { name: 'Replace…' }).click()
  const confirm = page.getByRole('dialog', { name: /^Replace the .* geometry\?$/ })
  await expect(confirm.getByRole('list', { name: 'Calculations replaced' }).getByRole('listitem')).toHaveCount(2)
  await confirm.getByRole('button', { name: 'Replace', exact: true }).click()
  await expect(confirm).toHaveCount(0)
  await expect(row).toContainText('Converged, imported')
  const calculations = await (await page.request.get(`/api/nodes/${id}/calculations`)).json()
  const frequencies = calculations.filter((c: { type: string }) => c.type === 'frequency')
  expect(frequencies).toHaveLength(1)
  expect(frequencies[0].result.imaginary_count).toBe(0)
})
