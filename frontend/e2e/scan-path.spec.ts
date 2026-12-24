import { expect, test, type Page } from '@playwright/test'
import { newInvestigation, canvasNode } from './helpers.ts'

// T-UI-18, D114: a scan path between two nodes joined by an edge, one of them a TS guess.
// D318b: it runs on this computer only, by the recipe (the run itself is T-LOC-62's).

type StartBody = {
  method: string
  points: number
  drive_order: string
  held: { end: string; atoms: number[] }[]
  drive: { atoms: number[]; from: number; to: number }[]
  constrain: { atoms: number[]; value: number }[]
}

/** Answers the dialog's Start with a refusal and keeps what it sent: the tests that look at the request need no job. */
async function refuseStart(page: Page): Promise<() => StartBody> {
  let body: StartBody | null = null
  await page.route('**/api/scan-paths/local', async (route) => {
    body = route.request().postDataJSON() as StartBody
    await route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ detail: 'stand-in refusal' }) })
  })
  return () => {
    expect(body).not.toBeNull()
    return body as unknown as StartBody
  }
}

// Glycerol, the first conformer of the CREST fixture.
const GLYCEROL = [
  ['C', -0.0332, 0.7994, -0.5076],
  ['C', -1.2461, -0.1282, -0.6919],
  ['C', 1.2859, 0.0096, -0.6494],
  ['O', -0.0918, 1.3936, 0.7707],
  ['O', 1.4328, -0.939, 0.3852],
  ['O', -1.3669, -0.9917, 0.4109],
  ['H', -0.5409, -1.4994, 0.4729],
  ['H', -0.6544, 0.8197, 1.3149],
  ['H', 1.4764, -0.4464, 1.2156],
  ['H', -0.0489, 1.5988, -1.2563],
  ['H', -2.1661, 0.4616, -0.7178],
  ['H', -1.1543, -0.6846, -1.6333],
  ['H', 2.1279, 0.712, -0.6458],
  ['H', 1.2934, -0.5480, -1.5877],
] as const

function xyz(atoms: readonly (readonly [string, number, number, number])[]): string {
  return `${atoms.length}\n\n${atoms.map(([e, x, y, z]) => `${e} ${x} ${y} ${z}`).join('\n')}\n`
}

/** The atoms in reverse order, turned 90° about z and shifted. */
const reversed = [...GLYCEROL].reverse().map(([e, x, y, z]) => [e, -y + 2, x - 1, z + 3] as const)

test('a scan path to a TS guess asks for its coordinates and starts on this computer', async ({ page }) => {
  test.slow() // software WebGL is slow on the Windows runners
  await newInvestigation(page, 'Scan path test')
  // The end is the start numbered backwards with one O–H stretched to a partial bond: a guess.
  const stretched = reversed.map((atom, i) => (i === reversed.length - 7 ? (['H', atom[1] + 0.45, atom[2] + 0.45, atom[3]] as const) : atom))
  const ids: string[] = []
  for (const body of [
    { label: 'start', xyz: xyz(GLYCEROL), pos_x: 100, pos_y: 100, charge: 0, multiplicity: 1 },
    { label: 'guess', xyz: xyz(stretched), pos_x: 400, pos_y: 100, role: 'transition_state' },
  ]) {
    const response = await page.request.post('/api/nodes', { data: body })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBeTruthy()
  // A pair fixed the last time these two were scanned, let go below to ask for a new plan.
  await page.evaluate(
    ([start, end]) => localStorage.setItem('chembook3d.scanPathPairs', JSON.stringify({ [`${start}:${end}`]: [[1, 14]] })),
    ids,
  )
  await page.reload()
  await canvasNode(page, 'guess').click()
  await canvasNode(page, 'start').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  // The edge runs from start to guess, whatever the order of selection.
  await expect(dialog.getByLabel('Scan path plan')).toContainText('From “start” to “guess”')
  await expect(dialog.getByLabel('Match summary')).toContainText('1 bond breaks')
  await expect(dialog.getByText('“guess” is a TS guess with no imaginary mode to read')).toBeVisible()
  // T-UI-128, D318b: only this computer, with the three methods; the ones not installed are
  // greyed with their reason (the stand-in tools have neither g-xTB nor MACE-OMOL-0).
  await expect(dialog.getByRole('radiogroup', { name: 'Run with' })).toHaveCount(0)
  await expect(dialog.getByLabel('Solvent')).toHaveCount(0)
  const method = dialog.getByLabel('Method')
  for (const name of ['GFN2-xTB', 'g-xTB', 'MACE-OMOL-0']) await expect(method.locator('option', { hasText: name })).toHaveCount(1)
  const gxtb = method.locator('option', { hasText: 'g-xTB' })
  await expect(gxtb).toBeDisabled()
  await expect(gxtb).toHaveAttribute('title', /g-xTB is not installed/)
  await expect(method.locator('option', { hasText: 'MACE-OMOL-0' })).toBeDisabled()
  await expect(dialog.getByLabel('Scan path estimate')).toContainText('at most 4 strategies within 60 minutes')
  const send = dialog.getByRole('button', { name: 'Start' })
  await expect(send).toBeDisabled()
  const held = dialog.getByLabel('Held at the end')
  const boxes = held.getByRole('checkbox')
  expect(await boxes.count()).toBeGreaterThan(0)
  await boxes.first().check()
  await expect(send).toBeEnabled()
  await boxes.first().uncheck()
  // A coordinate typed by hand is held too.
  await dialog.getByLabel('Atoms to hold').fill('1 2 3')
  await dialog.getByRole('button', { name: 'Add', exact: true }).click()
  const typed = held.getByRole('checkbox', { name: 'Hold angle 1–2–3' })
  await expect(typed).toBeChecked()
  // A new plan, here without the fixed pair, keeps it.
  await dialog.getByRole('button', { name: 'Review' }).click()
  await dialog.getByRole('button', { name: 'Clear all' }).click()
  await expect(dialog.getByLabel('Fixed pairs')).toHaveCount(0)
  await expect(typed).toBeChecked()
  // Two points keep the stand-in job short; it runs for real and is listed under Local jobs.
  await dialog.getByLabel('Points').fill('2')
  await send.click()
  await expect(dialog).toBeHidden()
  const jobs = (await (await page.request.get('/api/local/jobs')).json()) as { kind: string; scan_path: { start_label: string } | null; recipe: { strategies: { name: string }[] } }[]
  expect(jobs).toHaveLength(1)
  expect(jobs[0].scan_path?.start_label).toBe('start')
  expect(jobs[0].recipe.strategies.map((t) => t.name)).toContain('concerted')
})

test('a coordinate typed by hand is held at a TS that is the start of the path', async ({ page }) => {
  test.slow() // software WebGL is slow on the Windows runners
  await newInvestigation(page, 'Scan path from a TS')
  const stretched = reversed.map((atom, i) => (i === reversed.length - 7 ? (['H', atom[1] + 0.45, atom[2] + 0.45, atom[3]] as const) : atom))
  const ids: string[] = []
  for (const body of [
    { label: 'guess', xyz: xyz(stretched), pos_x: 100, pos_y: 100, role: 'transition_state', charge: 0, multiplicity: 1 },
    { label: 'product', xyz: xyz(GLYCEROL), pos_x: 400, pos_y: 100, charge: 0, multiplicity: 1 },
  ]) {
    const response = await page.request.post('/api/nodes', { data: body })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'guess').click()
  await canvasNode(page, 'product').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  await expect(dialog.getByLabel('Scan path plan')).toContainText('From “guess” to “product”')
  const held = dialog.getByLabel('Held at the start')
  await expect(held).toBeVisible()
  const atoms = dialog.getByLabel('Atoms to hold')
  await atoms.fill('2 3')
  await atoms.press('Enter')
  const typed = held.getByRole('checkbox', { name: 'Hold distance 2–3' })
  await expect(typed).toBeChecked()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  // The same bond typed the other way round is not listed twice.
  await typed.uncheck()
  await atoms.fill('3 2')
  await atoms.press('Enter')
  await expect(held.getByRole('checkbox', { name: /^Hold distance (2–3|3–2)$/ })).toHaveCount(1)
  await expect(typed).toBeChecked()
  await expect(dialog.getByRole('button', { name: 'Start' })).toBeEnabled()
})

test('two conformers get a warning that no bond changes', async ({ page }) => {
  // T-UI-20, D116: the same structure numbered backwards and turned: nothing forms or breaks.
  test.slow() // software WebGL is slow on the Windows runners
  await newInvestigation(page, 'Scan path between conformers')
  const ids: string[] = []
  for (const body of [
    { label: 'one', xyz: xyz(GLYCEROL), pos_x: 100, pos_y: 100, charge: 0, multiplicity: 1 },
    { label: 'two', xyz: xyz(reversed), pos_x: 400, pos_y: 100, charge: 0, multiplicity: 1 },
  ]) {
    const response = await page.request.post('/api/nodes', { data: body })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'one').click()
  await canvasNode(page, 'two').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  await expect(dialog.getByLabel('Scan path plan')).toContainText('From “one” to “two”')
  await expect(dialog.getByLabel('Scan path warning')).toContainText('No bond forms or breaks')
  await expect(dialog.getByRole('button', { name: 'Start' })).toBeEnabled()
})

test('your own coordinates to drive are sent with the request', async ({ page }) => {
  // T-UI-22, D119: rows typed under "Drive these", a dihedral the other way round, a held TS
  // coordinate shown greyed and refused as a row, "in this order", and the job's `drive`.
  test.slow() // software WebGL is slow on the Windows runners
  await newInvestigation(page, 'Scan path with own coordinates')
  const stretched = reversed.map((atom, i) => (i === reversed.length - 7 ? (['H', atom[1] + 0.45, atom[2] + 0.45, atom[3]] as const) : atom))
  const ids: string[] = []
  for (const body of [
    { label: 'start', xyz: xyz(GLYCEROL), pos_x: 100, pos_y: 100, charge: 0, multiplicity: 1 },
    { label: 'guess', xyz: xyz(stretched), pos_x: 400, pos_y: 100, role: 'transition_state' },
  ]) {
    const response = await page.request.post('/api/nodes', { data: body })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'start').click()
  await canvasNode(page, 'guess').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  await expect(dialog.getByLabel('Scan path plan')).toContainText('From “start” to “guess”')
  const drive = dialog.getByLabel('Drive these')
  await expect(drive.getByRole('table')).toHaveCount(0)
  await dialog.getByLabel('Atoms to hold').fill('1 2')
  await dialog.getByRole('button', { name: 'Add', exact: true }).click()
  // The held coordinate is driven anyway: shown greyed, and refused as a row of its own.
  await expect(drive.getByLabel('Held distance 1–2')).toContainText('held at the TS')
  const atoms = dialog.getByLabel('Atoms to drive')
  await atoms.fill('2 1')
  await atoms.press('Enter')
  await expect(drive.getByRole('alert')).toContainText('is held at the TS')

  await atoms.fill('4 1 2 6')
  await atoms.press('Enter')
  const from = drive.getByLabel('From dihedral 4–1–2–6')
  const to = drive.getByLabel('To dihedral 4–1–2–6')
  const start = Number(await from.inputValue())
  const short = Number(await to.inputValue())
  expect(Math.abs(short - start)).toBeLessThanOrEqual(180)
  await drive.getByRole('button', { name: 'Other way round' }).click()
  const long = Number(await to.inputValue())
  expect(Math.abs(long - short)).toBeCloseTo(360, 1)
  await atoms.fill('1 3')
  await dialog.getByRole('button', { name: 'Add a coordinate to drive' }).click()
  await drive.getByLabel('From distance 1–3').fill('2.6')
  await drive.getByText('staged first').click()
  await drive.getByRole('button', { name: 'Move distance 1–3 up' }).click()
  await expect(drive.getByRole('row').nth(2)).toContainText('1. distance')
  // D318b: "staged first" is offered on this computer too, and goes with the request.
  const request = await refuseStart(page)
  await dialog.getByRole('button', { name: 'Start' }).click()
  await expect(dialog.getByRole('alert')).toContainText('stand-in refusal')
  const sent = request()
  expect(sent.drive_order).toBe('staged')
  expect(sent.drive.map((c) => c.atoms)).toEqual([
    [1, 3],
    [4, 1, 2, 6],
  ])
  expect(sent.drive[0].from).toBeCloseTo(2.6, 3)
  expect(sent.drive[1].to).toBeCloseTo(long, 1)
})

test('coordinates to keep fixed are sent with the request', async ({ page }) => {
  // T-UI-72, D196: rows typed under "Constrain these", at the start's value unless typed, a
  // note when the end differs, refused when held at the TS or driven, and the job's `constrain`.
  test.slow() // software WebGL is slow on the Windows runners
  await newInvestigation(page, 'Scan path with fixed coordinates')
  const stretched = reversed.map((atom, i) => (i === reversed.length - 7 ? (['H', atom[1] + 0.45, atom[2] + 0.45, atom[3]] as const) : atom))
  const ids: string[] = []
  for (const body of [
    { label: 'start', xyz: xyz(GLYCEROL), pos_x: 100, pos_y: 100, charge: 0, multiplicity: 1 },
    { label: 'guess', xyz: xyz(stretched), pos_x: 400, pos_y: 100, role: 'transition_state' },
  ]) {
    const response = await page.request.post('/api/nodes', { data: body })
    expect(response.ok()).toBeTruthy()
    ids.push(((await response.json()) as { id: string }).id)
  }
  const edge = await page.request.post('/api/transitions', { data: { source_id: ids[0], target_id: ids[1] } })
  expect(edge.ok()).toBeTruthy()
  await page.reload()
  await canvasNode(page, 'start').click()
  await canvasNode(page, 'guess').click({ modifiers: ['Control'] })
  await page.getByLabel('Selection inspector').getByRole('button', { name: 'Scan path…' }).click()

  const dialog = page.getByRole('dialog', { name: 'Scan path' })
  await expect(dialog.getByLabel('Scan path plan')).toContainText('From “start” to “guess”')
  const fixed = dialog.getByLabel('Constrain these')
  await expect(fixed.getByRole('table')).toHaveCount(0)
  await dialog.getByLabel('Atoms to hold').fill('1 2')
  await dialog.getByRole('button', { name: 'Add', exact: true }).click()
  await dialog.getByLabel('Atoms to drive').fill('1 3')
  await dialog.getByRole('button', { name: 'Add a coordinate to drive' }).click()
  const atoms = dialog.getByLabel('Atoms to constrain')
  // Held at the TS or driven: neither can stay fixed.
  await atoms.fill('2 1')
  await atoms.press('Enter')
  await expect(fixed.getByRole('alert')).toContainText('is held at the TS')
  await atoms.fill('3 1')
  await atoms.press('Enter')
  await expect(fixed.getByRole('alert')).toContainText('is driven above')

  await atoms.fill('2 6')
  await atoms.press('Enter')
  await atoms.fill('4 1 2 6')
  await dialog.getByRole('button', { name: 'Add a coordinate to constrain' }).click()
  await expect(fixed.getByRole('alert')).toHaveCount(0)
  const bond = fixed.getByLabel('Keep distance 2–6 at')
  const start = Number(await bond.inputValue())
  expect(start).toBeGreaterThan(1.3)
  expect(start).toBeLessThan(1.5)
  // Both ends share the value: no note until another value is typed.
  const row = fixed.getByLabel('Constrain distance 2–6')
  await expect(row.getByRole('note')).toHaveCount(0)
  await bond.fill('')
  await expect(dialog.getByRole('button', { name: 'Start' })).toBeDisabled()
  await bond.fill('1.6')
  await expect(row.getByRole('note')).toContainText('the end differs here')
  const dihedral = Number(await fixed.getByLabel('Keep dihedral 4–1–2–6 at').inputValue())
  const request = await refuseStart(page)
  await dialog.getByRole('button', { name: 'Start' }).click()
  await expect(dialog.getByRole('alert')).toContainText('stand-in refusal')
  const sent = request().constrain
  expect(sent.map((c) => c.atoms)).toEqual([
    [2, 6],
    [4, 1, 2, 6],
  ])
  expect(sent[0].value).toBeCloseTo(1.6, 3)
  expect(sent[1].value).toBeCloseTo(dihedral, 1)
})
