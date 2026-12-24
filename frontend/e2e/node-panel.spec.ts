import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { E2E_DIR, openDemo, canvasNode, newInvestigation, deferred, pageSettled, showOverview } from './helpers.ts'
import { WATER } from './local-jobs-helpers.ts'

// T-UI-56, D179 (UI3): the node panel leads with what the node is and its numbers. A sticky
// header holds the TS tag and the name on one line, two actions and a ⋯ menu for the rare ones,
// a meta row, the stat strip (the card's ΔG, the imaginary frequencies, the absolute energy) and
// a jump bar that scrolls the one panel to each section.

const card = canvasNode

test('the node panel: header, stat strip, ⋯ menu by keyboard, jump bar', async ({ page }) => {
  // A window low enough that what follows Calculations fills the panel, so the jump bar can
  // scroll it up to the header (in the full height, the demo's A-S2 has too little below it).
  await page.setViewportSize({ width: 1600, height: 800 })
  await openDemo(page)
  await page.getByRole('button', { name: 'Energy', exact: true }).click()
  await card(page, 'T-S0').click()
  const inspector = page.getByLabel('Node inspector')
  await inspector.getByRole('button', { name: 'Use as energy reference' }).click()
  await card(page, 'A-S2').click()

  // The header: TS tag and the name in 20 px on one line, and what the node is in one row.
  const head = inspector.locator('.node-head')
  await expect(head).toHaveCSS('position', 'sticky')
  await expect(head.locator('.ts-mark')).toHaveText('TS')
  const title = head.getByRole('heading', { name: 'A-S2' })
  await expect(title).toHaveCSS('font-size', '20px')
  await expect(title).toHaveCSS('white-space', 'nowrap')
  await expect(title).toHaveCSS('text-overflow', 'ellipsis')
  expect((await title.boundingBox())!.height).toBeLessThan(30)
  const meta = head.locator('.node-meta')
  await expect(meta).toContainText('Planned')
  await expect(meta).toContainText('Branch A')
  await expect(meta).toContainText('Step [2+2] TS')
  await expect(meta.getByText('2 calculations', { exact: true })).toBeVisible()

  // The stat strip: the card's ΔG from the reference, the TS's one imaginary frequency, and the
  // absolute G at the level.
  const stats = head.getByRole('definition')
  await expect(head.getByRole('term').first()).toHaveText('ΔG (rel. T-S0)')
  await expect(stats.first()).toHaveText('14.80 kcal/mol')
  await expect(card(page, 'A-S2').locator('.cnode-energy')).toHaveText('ΔG 14.80')
  await expect(stats.nth(1)).toHaveText('1')
  await expect(stats.nth(1)).not.toHaveClass(/warn/)
  await expect(head.getByRole('term').nth(2)).toContainText('G (')
  await expect(stats.nth(2)).toHaveText(/^−\d+\.\d{8} Eh$/)

  // The ⋯ menu: Enter opens it on its first item, ↓ moves, Escape closes it onto the button; a
  // click outside closes it too.
  const more = head.getByRole('button', { name: 'More node actions' })
  await more.focus()
  await page.keyboard.press('Enter')
  const menu = page.getByRole('menu', { name: 'More node actions' })
  await expect(menu.getByRole('menuitem')).toHaveText([/^IRC…/, 'Refine geometry…', 'Single point on this computer…', 'Conformer search (CREST)…', 'Split into branches…', 'Delete node'])
  await expect(menu.getByRole('menuitem', { name: 'IRC…' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(menu.getByRole('menuitem', { name: 'Refine geometry…' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(more).toBeFocused()
  await more.click()
  await expect(menu).toBeVisible()
  await title.click()
  await expect(menu).toHaveCount(0)

  // The jump bar: Calculations scrolls its section to just under the header and is marked.
  const jump = head.getByRole('navigation', { name: 'Sections' })
  await expect(jump.getByRole('link')).toHaveText(['Details', '3D & xyz', 'Calculations2', 'Transitions2', 'Notes', 'History'])
  await jump.getByRole('link', { name: /^Calculations/ }).click()
  await expect(jump.getByRole('link', { name: /^Calculations/ })).toHaveAttribute('aria-current', 'location')
  const section = inspector.getByRole('region', { name: 'Calculations section' })
  await expect
    .poll(async () => {
      const top = (await section.boundingBox())!.y
      const bottom = (await head.boundingBox())!.y + (await head.boundingBox())!.height
      return top >= bottom - 1 && top < bottom + 40
    })
    .toBe(true)
  await jump.getByRole('link', { name: 'Details' }).click()
  await expect(jump.getByRole('link', { name: 'Details' })).toHaveAttribute('aria-current', 'location')
  await expect.poll(() => inspector.getByLabel('Label', { exact: true }).isVisible()).toBe(true)
})

test('the stat strip flags a TS whose frequency job has no imaginary frequency', async ({ page }) => {
  await openDemo(page)
  // Until the calculations are in, the strip does not say that there is no frequency job.
  let answer = () => {}
  const looked = new Promise<void>((done) => (answer = done))
  await page.route('**/api/nodes/*/calculations', async (route) => {
    await looked
    await route.continue()
  })
  await card(page, 'B-S1').click()
  const inspector = page.getByLabel('Node inspector')
  await expect(inspector.getByTitle('Loading the calculations…')).toBeVisible()
  await expect(inspector.getByTitle('No frequency job on this node')).toHaveCount(0)
  answer()
  const imaginary = inspector.locator('.node-head').getByRole('definition').nth(1)
  await expect(imaginary).toHaveText('0')
  await inspector.getByLabel('Role').selectOption('transition_state')
  // W-IMAG-TS on its frequency job: amber, with a ⚠ and what a TS needs.
  await expect(imaginary).toHaveText('0 ⚠ TS expects 1')
  await expect(imaginary).toHaveClass(/warn/)
  await expect(inspector.locator('.node-head .ts-mark')).toHaveText('TS')
  // A minimum again: no warning.
  await inspector.getByLabel('Role').selectOption('minimum')
  await expect(imaginary).toHaveText('0')
})

// T-UI-124, D308: the calculation the node's geometry comes from carries a "Node geometry" tag;
// Use as node geometry on another one with the node's atoms moves the node and the tag.
test('the calculation the node geometry comes from is tagged and can be picked', async ({ page }) => {
  await newInvestigation(page, 'Pick the node geometry')
  // A guess pre-optimized with HF, then optimized with B3LYP (tests/gaussian_text.py)
  const guess = WATER.replace('0.117300', '0.167300')
  const made = await page.request.post('/api/nodes', { data: { label: 'water', xyz: guess, charge: 0, multiplicity: 1 } })
  const id = (await made.json()).id
  for (const name of ['W_pre.log', 'W_dft.log']) {
    const buffer = readFileSync(join(E2E_DIR, 'geometry', name))
    const plan = await page.request.post('/api/imports', { params: { filename: name, node_id: id }, data: buffer })
    expect(plan.ok()).toBeTruthy()
    const token = (await plan.json()).token
    expect((await page.request.post(`/api/imports/${token}/commit`, { data: { target_node_id: id } })).ok()).toBeTruthy()
  }
  await page.reload()

  await canvasNode(page, 'water').click()
  const inspector = page.getByLabel('Node inspector')
  const list = inspector.getByRole('list', { name: 'Calculations' })
  const optimizations = list.getByRole('listitem').filter({ has: page.getByText('Optimization', { exact: true }) })
  const hf = optimizations.filter({ hasText: 'HF/STO-3G' })
  const dft = optimizations.filter({ hasText: 'B3LYP' })
  const tag = list.getByText('Node geometry', { exact: true })
  await expect(tag).toHaveCount(1)
  await expect(dft.getByText('Node geometry', { exact: true })).toBeVisible()
  await expect(tag).toHaveAttribute('title', /3D structure and geometry level come from this calculation/)

  await dft.getByRole('button').first().click()
  await expect(dft.getByRole('button', { name: 'Use as node geometry' })).toHaveCount(0)
  await hf.getByRole('button').first().click()
  await hf.getByRole('button', { name: 'Use as node geometry' }).click()
  await expect(hf.getByText('Node geometry', { exact: true })).toBeVisible()
  await expect(tag).toHaveCount(1)
  await expect(hf.getByRole('button', { name: 'Use as node geometry' })).toHaveCount(0)
  await dft.getByRole('button').first().click()
  await expect(dft.getByRole('button', { name: 'Use as node geometry' })).toBeVisible()
  const history = await (await page.request.get('/api/history', { params: { record_id: id } })).json()
  expect(history[0]).toMatchObject({ field: 'geometry', action: 'update' })
})

// D323: a save selects nothing and is sent once, changes made quickly build on each other, and
// text not saved yet is still there after looking at another node.
test('saving a field keeps the selection, and typed text is kept per node', async ({ page }) => {
  await openDemo(page)
  const inspector = page.getByLabel('Node inspector')
  const heading = inspector.locator('.node-head h2')
  const label = inspector.getByLabel('Label', { exact: true })
  const stored = async (name: string) =>
    (await (await page.request.get('/api/canvas')).json()).nodes.find((n: { label: string }) => n.label === name)
  const patches: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().includes('/api/nodes/')) patches.push(request.postData() ?? '')
  })
  const patched = () => page.waitForResponse((response) => response.request().method() === 'PATCH')

  // Leaving an edited label saves it, and the node clicked stays selected.
  await card(page, 'T-S0').click()
  await label.fill('T renamed')
  const saved = patched()
  const refetched = page.waitForResponse('**/api/canvas')
  await card(page, 'A-S1').click()
  await (await saved).finished()
  await (await refetched).finished()
  await expect(card(page, 'T renamed')).toBeVisible()
  await pageSettled(page)
  await expect(heading).toHaveText('A-S1')

  // Enter and then leaving the field is one save.
  const held = deferred()
  await page.route('**/api/nodes/*', async (route) => {
    if (route.request().method() === 'PATCH') await held.promise
    await route.continue()
  })
  patches.length = 0
  await label.fill('A renamed')
  await label.press('Enter')
  await showOverview(page)
  held.resolve()
  await expect(card(page, 'A renamed')).toBeVisible()
  expect(patches).toHaveLength(1)
  await page.unroute('**/api/nodes/*')

  // A second tag added before the canvas is read again does not drop the first.
  await card(page, 'B-S1').click()
  const reread = deferred()
  await page.route('**/api/canvas', async (route) => {
    await reread.promise
    await route.continue()
  })
  for (const tag of ['one', 'two']) {
    const answer = patched()
    await inspector.getByLabel('New tag').fill(tag)
    await inspector.getByLabel('New tag').press('Enter')
    await (await answer).finished()
  }
  reread.resolve()
  await expect.poll(async () => (await stored('B-S1')).tags).toEqual(['one', 'two'])
  await page.unroute('**/api/canvas')

  // Notes and coordinates typed but not saved are there again after another node.
  const notes = inspector.getByRole('region', { name: 'Notes', exact: true })
  const xyz = inspector.getByLabel('xyz text')
  await notes.getByRole('button', { name: 'Edit notes' }).click()
  await notes.getByLabel('Notes text').fill('Half a thought')
  const typed = `${await xyz.inputValue()}\nHe 0 0 0`
  await xyz.fill(typed)
  await card(page, 'A renamed').click()
  await expect(heading).toHaveText('A renamed')
  await card(page, 'B-S1').click()
  await expect(notes.getByLabel('Notes text')).toHaveValue('Half a thought')
  await expect(xyz).toHaveValue(typed)

  // A change of the stored notes meanwhile is said, and the typed text stays; Cancel shows it.
  const id = (await stored('B-S1')).id
  await page.request.patch(`/api/nodes/${id}`, { data: { notes: 'Written elsewhere' } })
  await expect(notes.getByRole('note')).toContainText('The saved notes changed after you started writing')
  await expect(notes.getByLabel('Notes text')).toHaveValue('Half a thought')
  await notes.getByRole('button', { name: 'Cancel' }).click()
  await expect(notes).toContainText('Written elsewhere')
})
