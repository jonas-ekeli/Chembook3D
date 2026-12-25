import { readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'
import { DEMO_MISMATCH_TEMPLATE, canvasNode, deferred, openDemo, pageSettled, inPicker } from './helpers.ts'

// T-UI-58, D181 (UI9): the energy drawer's head is one compact row (Pathways with an icon,
// Profile | Table, the zoom as one group, Style…, one Export menu); on screen the profile's text
// is 1.25× the style's, a hovered level is drawn thicker with a tooltip, a click selects its node
// on the canvas and the canvas selection is marked; the saved figure has none of it.

/** The figure as saved: the SVG export's text. */
async function savedSvg(page: Page): Promise<string> {
  const download = page.waitForEvent('download')
  await page.getByLabel('Energy drawer').getByRole('button', { name: 'Export ▾' }).click()
  await page.getByRole('menuitem', { name: 'Profile as SVG' }).click()
  return readFileSync(await (await download).path(), 'utf8')
}

test('energy drawer: a compact head and a profile you can point at', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  await expect(drawer.getByRole('group', { name: 'Pathway B' })).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  const head = drawer.locator('.drawer-head')

  // The head: one row, the tabs Profile | Table, one Fit, no separate save buttons.
  const pathways = head.getByRole('button', { name: 'Pathways' })
  await expect(pathways).toHaveAttribute('aria-pressed', 'true')
  await expect(pathways.locator('svg')).toHaveCount(1)
  await expect(head.getByRole('group', { name: 'Drawer tab' }).getByRole('button')).toHaveText(['Profile', 'Table'])
  const zoom = head.getByRole('group', { name: 'Zoom' }).getByRole('button')
  await expect(zoom).toHaveText(['−', 'Fit', '+'])
  await expect(head.getByRole('button', { name: /^Save profile/ })).toHaveCount(0)
  await expect(head.getByRole('button', { name: 'Style…' })).toBeVisible()
  expect((await head.boundingBox())!.height).toBeLessThan(44)
  await head.getByRole('button', { name: 'Export ▾' }).click()
  await expect(page.getByRole('menu', { name: 'Export' }).getByRole('menuitem')).toHaveText([
    'Profile as PNG',
    'Profile as SVG',
    'Table as CSV',
  ])
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu', { name: 'Export' })).toHaveCount(0)

  // On screen the text is 1.25× the style's 11 (the title 2 more).
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  const title = chart.locator('text', { hasText: /^ΔG.* at / })
  await expect(title).toHaveAttribute('font-size', String(11 * 1.25 + 2))

  // Hovering B-S2's name: its level thicker, and a dark tooltip with its numbers.
  const level = (label: string) => chart.locator('g.profile-level', { has: page.locator('text', { hasText: label }) })
  await chart.locator('text', { hasText: /^B-S2/ }).hover()
  const tip = page.getByRole('tooltip')
  await expect(tip).toContainText('B-S2')
  await expect(tip).toContainText('TS · [2+2] TS · branch B')
  await expect(tip).toContainText('ΔG (rel. T-S0)17.30 kcal/mol')
  // D177: from the lowest point since the previous TS (B-S1, −2.10), as the table's column.
  await expect(tip).toContainText('ΔG‡ from B-S119.40 kcal/mol')
  await expect(tip).toContainText('Click to select it on the canvas')
  expect(await tip.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe('rgb(28, 36, 48)')
  const bs2 = level('B-S2').locator('line.profile-level-line')
  await expect(bs2).toHaveClass(/hovered/)
  expect(Number(await bs2.getAttribute('stroke-width'))).toBeGreaterThan(3.5)
  // A minimum: a real minus sign and no barrier.
  await chart.locator('text', { hasText: /^A-S1$/ }).hover()
  await expect(tip).toContainText('A-S1')
  await expect(tip).toContainText('−3.20 kcal/mol')
  await expect(tip).not.toContainText('‡')
  await page.mouse.move(5, 5)
  await expect(tip).toHaveCount(0)

  // A click selects the node on the canvas; the canvas selection is marked on the chart.
  await chart.locator('text', { hasText: /^B-S2/ }).click()
  await expect(page.getByLabel('Node inspector').locator('.node-head')).toContainText('B-S2')
  await expect(chart.locator('.profile-selected')).toHaveCount(1)
  await expect(level('B-S2').locator('.profile-selected')).toHaveCount(1)
  await page.getByRole('group', { name: 'Node A-S1', exact: true }).click()
  await expect(level('A-S1').locator('.profile-selected')).toHaveCount(1)
  await expect(chart.locator('.profile-selected')).toHaveCount(1)

  // Zoomed, a click on a level still selects (the drag that pans starts only once it moves).
  await zoom.nth(2).click()
  await zoom.nth(2).click()
  await expect(zoom.nth(1)).toHaveText(/%$/)
  await chart.locator('text', { hasText: /^B-S2/ }).click()
  await expect(page.getByLabel('Node inspector').locator('.node-head')).toContainText('B-S2')
  // The level between − and + goes back to Fit, and from Fit to 100 %.
  await zoom.nth(1).click()
  await expect(zoom.nth(1)).toHaveText('Fit')
  await zoom.nth(1).click()
  await expect(zoom.nth(1)).toHaveText('100 %')
  await zoom.nth(1).click()
  await page.screenshot({ path: 'test-results/energy-drawer.png' })

  // The saved figure is the style's own, as the Style dialog previews it: the style's text
  // sizes and no hover, selection or screen marks, with a level hovered and B-S2 selected.
  await chart.locator('text', { hasText: /^B-S2/ }).hover()
  await expect(tip).toBeVisible()
  const svg = await savedSvg(page)
  expect(svg).toContain('font-size="13" font-weight="600"')
  expect(svg).not.toContain('15.75')
  for (const mark of ['profile-', 'transparent', 'style=', 'class=']) expect(svg).not.toContain(mark)
  await drawer.getByRole('button', { name: 'Style…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Profile style' })
  const preview = await dialog
    .getByLabel('Preview')
    .getByRole('img', { name: 'Energy profile' })
    .evaluate((element) => {
      const copy = element.cloneNode(true) as SVGSVGElement
      copy.removeAttribute('style')
      copy.removeAttribute('class')
      copy.querySelectorAll('[data-check]').forEach((mark) => mark.remove())
      return new XMLSerializer().serializeToString(copy)
    })
  expect(svg).toBe(preview)
  await dialog.getByRole('button', { name: 'Cancel' }).click()

  // The Table tab keeps Export (the CSV) but not the zoom or Style….
  await head.getByRole('button', { name: 'Table', exact: true }).click()
  await expect(head.getByRole('group', { name: 'Zoom' })).toHaveCount(0)
  await expect(head.getByRole('button', { name: 'Style…' })).toHaveCount(0)
  const csv = page.waitForEvent('download')
  await head.getByRole('button', { name: 'Export ▾' }).click()
  await page.getByRole('menuitem', { name: 'Table as CSV' }).click()
  expect((await csv).suggestedFilename()).toBe('energy-table Demo investigation Profile 1.csv')

  // D330: the palette's exports, also with the drawer closed or the canvas not drawn yet.
  const run = async (query: string) => {
    const file = page.waitForEvent('download')
    await page.keyboard.press('Control+k')
    await page.getByRole('dialog', { name: 'Command palette' }).getByRole('combobox').fill(query)
    await page.keyboard.press('Enter')
    return (await file).suggestedFilename()
  }
  await page.getByRole('button', { name: 'Profile and table' }).click()
  await expect(drawer).toBeHidden()
  expect(await run('profile as svg')).toBe('energy-profile.svg')
  await expect(drawer).toBeVisible()
  await page.getByRole('button', { name: 'History', exact: true }).click()
  expect(await run('csv')).toBe('energy-table Demo investigation Profile 1.csv')
  expect(await run('canvas image whole png')).toBe('canvas-full.png')
})

// T-UI-64, D188: a node label longer than the pathways list is wide wraps in the list, so the
// pathway's own buttons stay beside its name instead of under the profile; the node panel's
// head keeps its buttons in the window the same way.
test('energy drawer: a long node label wraps instead of hiding the pathway buttons', async ({ page }) => {
  const long = 'X2Prime_guess_from_scan_TSGO_part2_CAAC_iPr_otBu_conformer7'
  let id = ''
  await openDemo(page)
  const canvas = await (await page.request.get('/api/canvas')).json()
  id = canvas.nodes.find((n: { label: string }) => n.label === 'B-S1').id
  await page.request.patch(`/api/nodes/${id}`, { data: { label: long } })
  await page.getByRole('group', { name: 'Node T-S0', exact: true }).click()
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByRole('button', { name: 'Start at selected node', exact: true }).click()
  const pathway = drawer.getByRole('group', { name: /^Pathway / })
  const choice = pathway.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: long })
  await expect(choice).toBeVisible()

  const right = async (locator: typeof drawer) => {
    const box = (await locator.boundingBox())!
    return box.x + box.width
  }
  const list = await right(drawer.getByLabel('Pathways', { exact: true }))
  expect(list).toBeLessThanOrEqual((await drawer.locator('.drawer-main').boundingBox())!.x + 1)
  for (const button of [
    pathway.getByRole('button', { name: 'Undo step' }),
    pathway.getByRole('button', { name: 'Sterics' }),
    pathway.getByRole('button', { name: /^Remove pathway/ }),
    choice,
  ])
    expect(await right(button)).toBeLessThanOrEqual(list)
  // Taking the long node: its link in the pathway wraps too.
  await choice.click()
  const nodes = pathway.locator('.pathway-nodes')
  await expect(nodes).toContainText(long)
  expect(await right(pathway.getByRole('button', { name: /^Remove pathway/ }))).toBeLessThanOrEqual(list)
  expect(await right(nodes.getByRole('button', { name: long }))).toBeLessThanOrEqual(list)

  // T-S0's panel lists a transition to the long node; the head's buttons stay in the window.
  const panel = page.getByLabel('Node inspector')
  await expect(panel.getByLabel('Transitions')).toContainText(long)
  const width = page.viewportSize()!.width
  expect(await right(panel.getByRole('button', { name: 'More node actions' }))).toBeLessThanOrEqual(width)
  expect(await right(panel.getByLabel('Transitions'))).toBeLessThanOrEqual(width)
})

// T-UI-78, A138: a pathway that closes a cycle shows Turnover beside Undo step, Sterics and the
// remove button; its name keeps its width and the buttons wrap to the next line instead.
test('energy drawer: a pathway name is not squeezed by its buttons', async ({ page }) => {
  await openDemo(page)
  const canvas = await (await page.request.get('/api/canvas')).json()
  const id = (label: string) => canvas.nodes.find((n: { label: string }) => n.label === label).id
  const closing = await page.request.post('/api/transitions', { data: { source_id: id('B-S3'), target_id: id('T-S0') } })
  expect(closing.ok()).toBe(true)
  await page.getByRole('group', { name: 'Node B-S3', exact: true }).click()
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByRole('button', { name: 'Start at selected node', exact: true }).click()
  const pathway = drawer.getByRole('group', { name: /^Pathway / })
  // Single edges are followed: B-S3 → T-S0, then B-S1 on to the cycle's close at B-S3.
  await pathway.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: 'B-S1' }).click()
  await expect(pathway).toContainText('Cycle closed.')
  await expect(pathway.getByRole('button', { name: 'Turnover' })).toBeVisible()

  const name = pathway.locator('.pathway-head strong')
  await expect(name).toHaveText('B-S3 → B-S3')
  const box = (await name.boundingBox())!
  const lineHeight = parseFloat(await name.evaluate((el) => getComputedStyle(el).lineHeight))
  expect(box.height).toBeLessThan(lineHeight * 1.5) // one line
  const list = (await drawer.getByLabel('Pathways', { exact: true }).boundingBox())!
  for (const label of ['Undo step', 'Turnover', 'Sterics']) {
    const button = (await pathway.getByRole('button', { name: label }).boundingBox())!
    expect(button.x + button.width).toBeLessThanOrEqual(list.x + list.width)
  }
})

// T-UI-65, D189: Undo step offers every way on from the node before, so a fork can be taken
// the other way, and an edge drawn after a pathway stopped is offered when you come back.
test('energy drawer: a pathway can always go on after Undo step or a new edge', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  const a = drawer.getByRole('group', { name: 'Pathway A' })
  const choices = a.getByRole('group', { name: 'Continue with' })
  await choices.getByRole('button', { name: 'A-S3' }).click()
  await expect(a).toContainText('T-S0 → A-S1 → A-S3')
  await expect(choices).toHaveCount(0)

  // Back to the fork: both ways are offered again, and the other one can be taken.
  await a.getByRole('button', { name: 'Undo step' }).click()
  await expect(a.locator('.pathway-nodes')).toHaveText('T-S0 → A-S1')
  await expect(choices.getByRole('button')).toHaveText(['A-S2 ‡ 14.80', 'A-S3 −8.50'])
  await choices.getByRole('button', { name: 'A-S2' }).click()
  await expect(a).toContainText('T-S0 → A-S1 → A-S2')

  // One step back from a single edge offers that edge too.
  while ((await a.locator('.pathway-nodes').textContent()) !== 'T-S0 → A-S1') {
    const before = await a.locator('.pathway-nodes').textContent()
    await a.getByRole('button', { name: 'Undo step' }).click()
    await expect(a.locator('.pathway-nodes')).not.toHaveText(before!)
  }
  await a.getByRole('button', { name: 'Undo step' }).click()
  await expect(a.locator('.pathway-nodes')).toHaveText('T-S0')
  await expect(choices.getByRole('button')).toHaveText(['A-S1 −3.20'])

  // Pathway B stops at B-S3; an edge drawn from there later is offered after a reload.
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  const b = drawer.getByRole('group', { name: 'Pathway B' })
  await expect(b).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  await expect(b.getByRole('group', { name: 'Continue with' })).toHaveCount(0)
  const canvas = await (await page.request.get('/api/canvas')).json()
  const id = (label: string) => canvas.nodes.find((n: { label: string }) => n.label === label).id
  const closing = await page.request.post('/api/transitions', { data: { source_id: id('B-S3'), target_id: id('T-S0') } })
  expect(closing.ok()).toBe(true)
  // The drawer saves each change in turn (D190), here one per Undo step above: Pathway B is
  // saved last, and a reload before then loses it (Windows CI 2026-12-01).
  await expect
    .poll(async () => {
      const stored = (await (await page.request.get('/api/energy-profiles')).json()) as { paths: unknown[] }[]
      return stored[0]?.paths.length
    })
    .toBe(2)
  await page.reload()
  // D105: the drawer comes back open, with its pathways.
  const again = page.getByLabel('Energy drawer').getByRole('group', { name: 'Pathway B' })
  const onward = again.getByRole('group', { name: 'Continue with' })
  await expect(onward.getByRole('button')).toHaveText(['T-S0 0.00'])
  await onward.getByRole('button', { name: 'T-S0' }).click()
  await expect(again).toContainText('Cycle closed.')
})

// T-UI-66, D190: saved energy profiles. The first pathway makes "Profile 1"; each pathway has
// "Show on the figure" and any number are drawn together; New, Rename, Duplicate and Delete;
// the drawer comes back on the profile it had open, and the Analyses view opens any of them.
test('energy drawer: saved profiles with pathways shown on the figure', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  const picker = drawer.getByRole('combobox', { name: 'Open profile' })
  await expect(picker).toBeDisabled()
  await expect(picker).toHaveText('No saved profiles')

  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  await expect(picker.locator('option:checked')).toHaveText('Profile 1')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  const b = drawer.getByRole('group', { name: 'Pathway B' })
  await expect(b).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  // Both pathways drawn together: A's A-S1 and B's TS at 17.30.
  await expect(chart.locator('text', { hasText: /^A-S1/ })).toHaveCount(1)
  await expect(chart).toContainText('17.30')

  // Left off the figure, B stays in the list; ticked again, it is back.
  const showB = drawer.getByLabel('Show B on the figure')
  await showB.uncheck()
  await expect(chart).not.toContainText('17.30')
  await expect(chart.locator('text', { hasText: /^A-S1/ })).toHaveCount(1)
  await expect(b).toBeVisible()
  await drawer.getByLabel('Show A on the figure').uncheck()
  await expect(drawer.getByText('No pathway shown')).toBeVisible()
  await drawer.getByLabel('Show A on the figure').check()
  await showB.check()
  await expect(chart).toContainText('17.30')

  // A second profile, renamed, with B only.
  await drawer.getByRole('button', { name: 'New', exact: true }).click()
  await expect(picker.locator('option:checked')).toHaveText('Profile 2')
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(0)
  // Its pathway's save is held until after the switching below, as on a slow runner: the
  // profile must still open again as it was left.
  let release = () => {}
  const held = new Promise<void>((resolve) => (release = resolve))
  const saves = '**/api/energy-profiles/*'
  await page.route(saves, async (route) => {
    if (route.request().method() === 'PATCH' && 'paths' in (route.request().postDataJSON() ?? {})) await held
    await route.continue()
  })
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  await expect(drawer.getByRole('group', { name: 'Pathway B' })).toBeVisible()
  await drawer.getByRole('button', { name: 'Profile actions' }).click()
  await page.getByRole('menuitem', { name: 'Rename' }).click()
  await drawer.getByLabel('Profile name').fill('Only B')
  await drawer.getByLabel('Profile name').press('Enter')
  await expect(picker.locator('option:checked')).toHaveText('Only B')

  // Switching back finds Profile 1 as it was left.
  await picker.selectOption({ label: 'Profile 1' })
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(2)
  await picker.selectOption({ label: 'Only B' })
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(1)
  release()
  await expect
    .poll(async () => {
      const all = (await (await page.request.get('/api/energy-profiles')).json()) as { name: string; paths: unknown[] }[]
      return all.find((profile) => profile.name === 'Only B')?.paths.length
    })
    .toBe(1)
  await page.unroute(saves)

  // After a reload the drawer opens on the profile it had open, once the view is saved (a
  // reload cancels a save still on its way, which a slow runner showed).
  const profiles = (await (await page.request.get('/api/energy-profiles')).json()) as { id: string; name: string }[]
  const onlyB = profiles.find((profile) => profile.name === 'Only B')!.id
  await expect
    .poll(async () => (await (await page.request.get('/api/view-state')).json()).drawer?.profile_id)
    .toBe(onlyB)
  await page.reload()
  await expect(picker.locator('option:checked')).toHaveText('Only B')

  // The Analyses view lists the profiles and opens one in the drawer.
  await page.getByRole('button', { name: 'Analyses' }).click()
  const list = page.getByRole('navigation', { name: 'Analyses' }).getByRole('list', { name: 'Energy profiles' })
  await expect(list.getByRole('listitem')).toHaveText([
    'Profile 1 2 of 2 pathways shown · relative to T-S0',
    'Only B 1 of 1 pathway shown · relative to T-S0',
  ])
  await list.getByRole('button', { name: 'Profile 1' }).click()
  await expect(picker.locator('option:checked')).toHaveText('Profile 1')
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(2)

  // Duplicate, then delete the copy. The copy, with the same pathways, offers the same ways on.
  const onward = drawer.getByRole('group', { name: 'Pathway A' }).getByRole('group', { name: 'Continue with' })
  await expect(onward.getByRole('button')).toHaveText(['A-S2 ‡ 14.80', 'A-S3 −8.50'])
  await drawer.getByRole('button', { name: 'Profile actions' }).click()
  await page.getByRole('menuitem', { name: 'Duplicate' }).click()
  await expect(picker.locator('option:checked')).toHaveText('Profile 1 (copy)')
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(2)
  await expect(onward.getByRole('button')).toHaveText(['A-S2 ‡ 14.80', 'A-S3 −8.50'])
  await drawer.getByRole('button', { name: 'Profile actions' }).click()
  await page.getByRole('menuitem', { name: 'Delete…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Delete profile' })
  await expect(dialog).toContainText('“Profile 1 (copy)”')
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(picker.locator('option')).toHaveText(['Profile 1', 'Only B'])

  // A way on answered after another profile was opened is dropped, not written over it.
  type Saved = { name: string; paths: { ids: string[] }[] }
  const saved = async () => (await (await page.request.get('/api/energy-profiles')).json()) as Saved[]
  const onlyBPaths = async () => (await saved()).find((profile) => profile.name === 'Only B')!.paths
  const asBefore = await onlyBPaths()
  const answer = deferred()
  const extending = '**/api/pathways/extend'
  await page.route(extending, async (route) => {
    if (route.request().postDataJSON().follow) await answer.promise
    await route.continue()
  })
  await expect(picker.locator('option:checked')).toHaveText('Profile 1')
  const extended = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/api/pathways/extend' && r.request().postDataJSON().follow,
  )
  await onward.getByRole('button', { name: 'A-S2' }).click()
  await picker.selectOption({ label: 'Only B' })
  await expect(drawer.getByRole('group', { name: 'Pathway B' })).toBeVisible()
  answer.resolve()
  await (await extended).finished()
  await pageSettled(page)
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(1)
  await expect(drawer.getByRole('group', { name: 'Pathway B' })).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  expect(await onlyBPaths()).toEqual(asBefore)
  await page.unroute(extending)

  // A pathway started before the saved profiles are in joins the one about to open.
  await expect
    .poll(async () => (await (await page.request.get('/api/view-state')).json()).drawer?.profile_id)
    .toBe(onlyB)
  const listed = deferred()
  await page.route('**/api/energy-profiles', async (route) => {
    if (route.request().method() === 'GET') await listed.promise
    await route.continue()
  })
  await page.reload()
  await page.getByRole('group', { name: 'Node A-S1', exact: true }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Add to energy profile' }).click()
  const laidOut = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/pathways/extend')
  await page.getByRole('menuitem', { name: 'Start a new pathway here' }).click()
  await (await laidOut).finished()
  await pageSettled(page)
  listed.resolve()
  await expect(drawer.getByRole('group', { name: /^Pathway / })).toHaveCount(2)
  await expect.poll(async () => (await onlyBPaths()).length).toBe(2)
  expect((await saved()).map((profile) => profile.name)).toEqual(['Profile 1', 'Only B'])
})

// T-UI-70, D194: a pathway's step moved along the axis takes the steps after it along, the steps
// before it stay put; it is saved with the profile, goes into the saved figure, and moves back.
test('energy drawer: a step moved along the axis takes the later steps with it', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  const b = drawer.getByRole('group', { name: 'Pathway B' })
  await expect(b).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  const xOf = async (name: RegExp) => Number(await chart.locator('text', { hasText: name }).first().getAttribute('x'))
  await expect(chart.locator('text', { hasText: /^B-S3/ })).toHaveCount(1)
  const before = { s0: await xOf(/^T-S0/), s1: await xOf(/^B-S1/), s2: await xOf(/^B-S2/), s3: await xOf(/^B-S3/) }

  // D314: a click on a step's name chooses it, and its panel takes the list's place with the Move
  // buttons; a click on a level of the figure chooses a step as well.
  const panel = drawer.getByRole('group', { name: 'Step B-S2' })
  const move = panel.getByRole('group', { name: 'Move B along the axis' })
  const steps = b.locator('.pathway-nodes button.link')
  const menu = page.getByRole('menu', { name: 'Step B-S2' })
  await expect(panel).toHaveCount(0)
  await steps.nth(2).click()
  await expect(panel).toContainText('Move B-S2 and the steps after it along the axis')
  await expect(b).toHaveCount(0)
  await expect(move.getByRole('button', { name: 'Move back' })).toBeDisabled()
  // The arrows stay where they are as the step moves, so they can be clicked again at once.
  const onAt = await move.getByRole('button', { name: 'Move on' }).boundingBox()
  await move.getByRole('button', { name: 'Move on' }).click()
  await expect(move.getByLabel('Moved by')).toHaveText('+1')
  expect(await move.getByRole('button', { name: 'Move on' }).boundingBox()).toEqual(onAt)
  // The move is saved after it is drawn; the reload below must come after that save.
  const saved = page.waitForResponse(
    (r) => r.request().method() === 'PATCH' && r.url().includes('/energy-profiles/') && (r.request().postData() ?? '').includes('"by":2'),
  )
  await move.getByRole('button', { name: 'Move on' }).click()
  await expect(move.getByLabel('Moved by')).toHaveText('+2')
  // The figure gains two columns, so every column is narrower.
  await expect.poll(() => xOf(/^B-S2/)).toBeGreaterThan(before.s2)
  const after = { s0: await xOf(/^T-S0/), s1: await xOf(/^B-S1/), s2: await xOf(/^B-S2/), s3: await xOf(/^B-S3/) }
  // One column apart before; after, B-S2 is two more columns on and B-S3 still one after it.
  expect(before.s2 - before.s1).toBeCloseTo(before.s1 - before.s0, 0)
  const column = after.s1 - after.s0
  expect(after.s2 - after.s1).toBeCloseTo(3 * column, 0)
  expect(after.s3 - after.s2).toBeCloseTo(column, 0)
  // "All pathways" goes back to the list, which shows the move.
  await panel.getByRole('button', { name: 'All pathways' }).click()
  await expect(panel).toHaveCount(0)
  await expect(b.locator('.pathway-nodes')).toContainText('B-S1 → +2 B-S2')

  // Saved with the profile and in the saved figure.
  expect((await saved).ok()).toBe(true)
  await page.reload()
  await expect(b.locator('.pathway-nodes')).toContainText('B-S1 → +2 B-S2')
  await expect(panel).toHaveCount(0)
  const svg = await savedSvg(page)
  expect(svg).toContain('B-S2')

  // Back one column, then every step back where the pathway puts it. A right-click opens the
  // menu without selecting the step; it says how far the step is moved, and its "Move along the
  // axis" opens the panel.
  await steps.nth(2).click({ button: 'right' })
  await expect(menu.getByRole('menuitem', { name: 'Move along the axis' })).toContainText('+2')
  await expect(menu.getByRole('menuitem', { name: 'Put every step back' })).toBeVisible()
  await menu.getByRole('menuitem', { name: 'Move along the axis' }).click()
  await move.getByRole('button', { name: 'Move back' }).click()
  await expect(move.getByLabel('Moved by')).toHaveText('+1')
  await panel.getByRole('button', { name: 'Put every step back' }).click()
  await expect(panel.getByRole('button', { name: 'Put every step back' })).toBeDisabled()
  await expect.poll(() => xOf(/^B-S2/)).toBeCloseTo(before.s2, 0)
  // Escape goes back to the list too.
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(b.locator('.pathway-nodes')).toHaveText('T-S0 → B-S1 → B-S2 → B-S3')
})

// T-UI-71, D195: a click on a pathway's swatch opens its colours; the colour picked is drawn,
// saved with the profile and in the saved figure, and "Branch colour" goes back to the branch's.
test('energy drawer: a pathway takes the colour picked on its swatch', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  const line = chart.locator('g[aria-label="Profile B"] path').first()
  const branch = await line.getAttribute('stroke')
  const swatch = drawer.getByRole('button', { name: 'Colour of B' })
  await expect(swatch.locator('.swatch')).toHaveCSS('background-color', hexToRgb(branch!))

  await swatch.click()
  const pop = drawer.getByRole('dialog', { name: 'Colour of B' })
  await expect(pop.getByRole('button', { name: 'Branch colour' })).toBeDisabled()
  await pop.getByRole('radio', { name: 'Colour 2' }).click()
  await expect(pop).toHaveCount(0)
  await expect(line).toHaveAttribute('stroke', '#d55e00')
  await expect(swatch.locator('.swatch')).toHaveCSS('background-color', 'rgb(213, 94, 0)')
  // A's colour is its branch's still.
  await expect(chart.locator('g[aria-label="Profile A"] path').first()).not.toHaveAttribute(
    'stroke',
    '#d55e00',
  )

  // Kept with the profile, and in the saved figure. The drawer saves after it has drawn the
  // colour, and a reload would drop a save still on its way, so wait until it is stored.
  await expect
    .poll(async () =>
      ((await (await page.request.get('/api/energy-profiles')).json()) as { paths: { colour?: string | null }[] }[])
        .flatMap((p) => p.paths.map((path) => path.colour)),
    )
    .toContain('#d55e00')
  await page.reload()
  await expect(line).toHaveAttribute('stroke', '#d55e00')
  expect(await savedSvg(page)).toContain('#d55e00')

  // Any colour through the browser's colour field, then back to the branch's.
  await swatch.click()
  await expect(pop.getByRole('radio', { name: 'Colour 2' })).toHaveAttribute('aria-checked', 'true')
  // D330: moving in the picker only shows the colour; it is saved once, when the picking ends.
  const any = pop.getByLabel('Any colour')
  await inPicker(any, ['#101010', '#123456'])
  await expect(any).toHaveValue('#123456')
  await expect(line).not.toHaveAttribute('stroke', '#123456')
  await any.dispatchEvent('change')
  await expect(line).toHaveAttribute('stroke', '#123456')
  await pop.getByRole('button', { name: 'Branch colour' }).click()
  await expect(line).toHaveAttribute('stroke', branch!)
  await expect(pop).toHaveCount(0)
})

function hexToRgb(hex: string): string {
  const n = parseInt(hex.slice(1), 16)
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`
}

// T-UI-77, D205: each profile keeps its own reference for all its pathways, apart from the node
// cards' reference; it stays when a pathway is added, when profiles are switched and after a reload.
test('energy drawer: each profile keeps its own reference', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  const picker = drawer.getByRole('combobox', { name: 'Open profile' })
  const reference = drawer.getByLabel('Reference node')
  const idOf = async (label: string) =>
    ((await (await page.request.get('/api/canvas')).json()).nodes as { id: string; label: string }[]).find(
      (n) => n.label === label,
    )!.id
  const table = drawer.getByRole('table', { name: 'Energy table' })
  const zeroAt = async (label: string) => {
    await drawer.getByRole('button', { name: 'Table', exact: true }).click()
    await expect(table.locator('tbody tr').filter({ hasText: label }).first()).toContainText('0.00')
    await drawer.getByRole('button', { name: 'Profile', exact: true }).click()
  }

  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  await expect(picker.locator('option:checked')).toHaveText('Profile 1')
  await expect(reference).toHaveValue(await idOf('T-S0'))
  await reference.selectOption({ label: 'A-S1' })
  await zeroAt('A-S1')
  // Another pathway joins the profile at the same reference.
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  await expect(drawer.getByRole('group', { name: 'Pathway B' })).toContainText('T-S0 → B-S1')
  await expect(reference).toHaveValue(await idOf('A-S1'))

  // A second profile has its own.
  await drawer.getByRole('button', { name: 'New', exact: true }).click()
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'B' })
  await expect(reference).toHaveValue(await idOf('T-S0'))
  await reference.selectOption({ label: 'B-S1' })
  await zeroAt('B-S1')
  await picker.selectOption({ label: 'Profile 1' })
  await expect(reference).toHaveValue(await idOf('A-S1'))
  await picker.selectOption({ label: 'Profile 2' })
  await expect(reference).toHaveValue(await idOf('B-S1'))

  // The node cards keep theirs: none was set.
  await expect
    .poll(async () => ((await (await page.request.get('/api/energy-profiles')).json()) as { reference_id: string }[]).map((p) => p.reference_id))
    .toEqual([await idOf('A-S1'), await idOf('B-S1')])
  expect((await (await page.request.get('/api/view-state')).json()).reference_id).toBeNull()

  await page.reload()
  await expect(picker.locator('option:checked')).toHaveText('Profile 2')
  await expect(reference).toHaveValue(await idOf('B-S1'))
})

type SavedPath = { ids: string[]; shown: boolean }

/**
 * Does `change` to the open profile and resolves when the save it causes has come back. The
 * drawer saves every change, one save after the other, so a reload right after a change could
 * come before its save, and a save seen after a change could be an earlier change's. With
 * `holds`, only a save of pathways it accepts counts; without, the saves of the changes before
 * must have come back, as they have when each was made through here.
 */
async function saving(page: Page, change: () => Promise<unknown>, holds: (paths: SavedPath[]) => boolean = () => true) {
  const saved = page.waitForResponse((response) => {
    const request = response.request()
    if (request.method() !== 'PATCH' || !new URL(response.url()).pathname.startsWith('/api/energy-profiles/')) return false
    return holds((request.postDataJSON() as { paths: SavedPath[] }).paths)
  })
  await change()
  await saved
}

// T-UI-91, D221: a pathway removed by a slip comes back with Undo; a pathway already in the
// profile is not added again; a pathway that lost a node stays listed, not drawn, until removed.
test('energy drawer: Undo for a removed pathway, no pathway twice, a lost node is not a lost pathway', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  let drawer = page.getByLabel('Energy drawer')
  const add = drawer.getByLabel('Add branch pathway')
  const names = drawer.locator('.pathway .pathway-head strong')
  await add.selectOption({ label: 'A' })
  // A pathway is listed when the server has laid it out, so A must be in before B is asked for.
  await expect(names).toHaveText(['A'])
  await add.selectOption({ label: 'B' })
  const b = drawer.getByRole('group', { name: 'Pathway B' })
  await expect(b).toContainText('T-S0 → B-S1 → B-S2 → B-S3')
  const notice = drawer.locator('.pathway-notice')
  await expect(notice).toHaveCount(0)

  // The same pathway again: said, not added; a hidden one is shown instead.
  await add.selectOption({ label: 'B' })
  await expect(notice).toHaveText('“B” is already in this profile.')
  await expect(names).toHaveText(['A', 'B'])
  // The first save with a hidden pathway is this change's; the saves before it are in by then.
  await saving(
    page,
    () => b.getByRole('checkbox', { name: 'Show B on the figure' }).uncheck(),
    (paths) => paths.some((path) => !path.shown),
  )
  await saving(page, () => add.selectOption({ label: 'B' }))
  await expect(b.getByRole('checkbox', { name: 'Show B on the figure' })).toBeChecked()
  await expect(names).toHaveText(['A', 'B'])

  // Removed, then put back where it was.
  await saving(page, () => drawer.getByRole('button', { name: 'Remove pathway A' }).click())
  await expect(notice).toHaveText('Removed “A”. Undo')
  await expect(names).toHaveText(['B'])
  await saving(page, () => notice.getByRole('button', { name: 'Undo' }).click())
  await expect(names).toHaveText(['A', 'B'])
  await expect(notice).toHaveCount(0)

  // A pathway through a node that is then deleted.
  const canvas = await (await page.request.get('/api/canvas')).json()
  const start = canvas.nodes.find((n: { label: string }) => n.label === 'T-S0').id
  const made = await page.request.post('/api/nodes', { data: { label: 'Gone', pos_x: 0, pos_y: 660 } })
  expect(made.ok()).toBe(true)
  const gone = (await made.json()).id
  expect((await page.request.post('/api/transitions', { data: { source_id: start, target_id: gone } })).ok()).toBe(true)
  await page.reload()
  drawer = page.getByLabel('Energy drawer')
  await expect(drawer.locator('.pathway .pathway-head strong')).toHaveText(['A', 'B'])
  await page.getByRole('group', { name: 'Node T-S0', exact: true }).click()
  await saving(page, () => drawer.getByRole('button', { name: 'Start at selected node', exact: true }).click())
  const third = drawer.getByRole('group', { name: 'Pathway T-S0 → T-S0' })
  await saving(page, () => third.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: 'Gone' }).click())
  await expect(drawer.getByRole('group', { name: 'Pathway T-S0 → Gone' })).toBeVisible()
  expect((await page.request.delete(`/api/nodes/${gone}`)).ok()).toBe(true)
  await page.reload()
  drawer = page.getByLabel('Energy drawer')
  const lost = drawer.getByRole('group', { name: 'Pathway that lost a node' })
  await expect(lost).toContainText('Not drawn: a node on it was deleted')
  await expect(lost).toContainText('What is left: T-S0')
  await expect(drawer.locator('.pathway:not(.lost-path) .pathway-head strong')).toHaveText(['A', 'B'])
  const legend = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  await expect(legend).toContainText('B-S3')
  await expect(legend).not.toContainText('Gone')

  // Kept with the profile: changing something else saves it along, and it is still there.
  await saving(page, () => drawer.getByRole('checkbox', { name: 'Show A on the figure' }).uncheck())
  await page.reload()
  drawer = page.getByLabel('Energy drawer')
  await expect(drawer.getByRole('group', { name: 'Pathway that lost a node' })).toHaveCount(1)

  // Removed for good, after one more Undo.
  await saving(page, () => drawer.getByRole('button', { name: 'Remove the pathway that lost a node' }).click())
  await expect(drawer.getByRole('group', { name: 'Pathway that lost a node' })).toHaveCount(0)
  await saving(page, () => drawer.locator('.pathway-notice').getByRole('button', { name: 'Undo' }).click())
  await expect(drawer.getByRole('group', { name: 'Pathway that lost a node' })).toHaveCount(1)
  await saving(page, () => drawer.getByRole('button', { name: 'Remove the pathway that lost a node' }).click())
  await page.reload()
  drawer = page.getByLabel('Energy drawer')
  await expect(drawer.locator('.pathway .pathway-head strong')).toHaveText(['A', 'B'])
  await expect(drawer.getByRole('group', { name: 'Pathway that lost a node' })).toHaveCount(0)
})

// T-UI-92, D221 (W-COMPARE): a point with other atoms than the profile's reference has no
// relative energy; the note, the figure and the table say why. In the demo made with --mismatch,
// A-S2 is water among ethylenes (scripts/make_demo.py).
test('energy drawer: a point with other atoms than the reference is n/a, with the reason', async ({ page }) => {
  await openDemo(page, DEMO_MISMATCH_TEMPLATE)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  const a = drawer.getByRole('group', { name: 'Pathway A' })
  await a.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: 'A-S2' }).click()
  await expect(a).toContainText('T-S0 → A-S1 → A-S2 → A-S3')

  const notes = drawer.getByRole('list', { name: 'Energy notes' })
  await expect(notes).toContainText('W-COMPARE')
  await expect(notes).toContainText('No relative energy against the reference “T-S0” for A-S2 (O more, C2H2 fewer)')
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  const missing = chart.locator('text', { hasText: 'A-S2: n/a' })
  await expect(missing.locator('title')).toHaveText("Not the reference's atoms or charge: O more, C2H2 fewer (W-COMPARE)")
  // The points before and after it have the reference's atoms and keep their values.
  await expect(chart).toContainText('-3.20')
  await expect(chart).toContainText('-8.50')

  await drawer.getByRole('button', { name: 'Table', exact: true }).click()
  const row = drawer.getByRole('row', { name: /A-S2/ })
  await expect(row).toContainText('n/a')
  await expect(row.locator('td.check')).toContainText("Not the reference's atoms or charge: O more, C2H2 fewer")
  await expect(drawer.getByRole('row', { name: /A-S3/ })).toContainText('−8.50')
})

// T-UI-97, D228: a step's menu ends and starts the pathway there and branches off a second one;
// "Start before" grows a pathway at its start.
test('energy drawer: a step’s menu cuts and branches off a pathway, and Start before grows it', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await drawer.getByLabel('Add branch pathway').selectOption({ label: 'A' })
  const a = drawer.getByRole('group', { name: 'Pathway A' })
  const nodes = a.locator('.pathway-nodes')
  const steps = nodes.locator('button.link')
  const onward = a.getByRole('group', { name: 'Continue with' })
  const before = a.getByRole('group', { name: 'Start before' })
  await expect(nodes).toHaveText('T-S0 → A-S1')

  // D314 (d): a node's right-click menu on the canvas adds it after the pathway's last step (an arrow
  // joins them); a node already on the pathway is listed disabled, with the reason.
  await expect
    .poll(async () => (await (await page.request.get('/api/energy-profiles')).json())[0]?.paths.length)
    .toBe(1)
  const canvasNode = (label: string) => page.getByRole('group', { name: `Node ${label}`, exact: true })
  const addMenu = page.getByRole('menu', { name: 'Add to energy profile' })
  await canvasNode('A-S1').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Add to energy profile' }).click()
  await expect(addMenu.getByRole('menuitem')).toHaveText(['Add to A', 'Start a new pathway here'])
  await expect(addMenu.getByRole('menuitem', { name: 'Add to A' })).toBeDisabled()
  await expect(addMenu.getByRole('menuitem', { name: 'Add to A' })).toHaveAttribute('title', /already on the pathway/)
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  for (const [added, after] of [['A-S2', 'A-S1'], ['A-S3', 'A-S2']]) {
    await canvasNode(added).click({ button: 'right', position: { x: 20, y: 10 } })
    await page.getByRole('menuitem', { name: 'Add to energy profile' }).click()
    await expect(addMenu.getByRole('menuitem')).toHaveText([`After ${after} in A`, 'Start a new pathway here'])
    await saving(page, () => addMenu.getByRole('menuitem', { name: `After ${after} in A` }).click())
    await expect(nodes).toContainText(`→ ${added}`)
  }
  await expect(nodes).toHaveText('T-S0 → A-S1 → A-S2 → A-S3')

  // D314: a click chooses the step: its panel takes the list's place, named for it, and the step is
  // selected on the canvas too.
  await steps.nth(1).click()
  const panel = drawer.getByRole('group', { name: 'Step A-S1' })
  const menu = page.getByRole('menu', { name: 'Step A-S1' })
  await expect(panel.locator('.step-panel-head')).toHaveText('A-S1 · step 2 of A')
  await expect(page.getByLabel('Node inspector').locator('.node-head')).toContainText('A-S1')
  await expect(a).toHaveCount(0)
  // Nothing but A-S1 joins T-S0 and A-S2.
  await expect(panel.getByRole('button', { name: 'Swap for' })).toBeDisabled()
  await panel.getByRole('button', { name: 'End the pathway here' }).click()
  // The panel stays on the step while the pathway changes under it (A228), now its last: the ways
  // on are listed, and taking none changes nothing.
  await expect(panel.getByRole('button', { name: 'End the pathway here' })).toBeDisabled()
  await panel.getByRole('button', { name: 'Continue with' }).click()
  await expect(panel.getByRole('group', { name: 'Continue with: choices' }).getByRole('button')).toHaveText(['A-S2', 'A-S3'])
  await panel.getByRole('button', { name: 'All pathways' }).click()
  await expect(panel).toHaveCount(0)
  await expect(nodes).toHaveText('T-S0 → A-S1')
  await expect(onward.getByRole('button')).toHaveText(['A-S2 ‡ 14.80', 'A-S3 −8.50'])
  // No arrow leads in to T-S0, so there is nothing to start before.
  await expect(before).toHaveCount(0)

  await steps.nth(1).click({ button: 'right' })
  await expect(menu.getByRole('menuitem', { name: 'End the pathway here' })).toBeDisabled()
  await expect(menu.getByRole('menuitem', { name: 'Branch off here' })).toBeDisabled()
  await menu.getByRole('menuitem', { name: 'Start the pathway here' }).click()
  await expect(nodes).toHaveText('A-S1')
  await expect(before.getByRole('button')).toHaveText(['T-S0 3.20'])
  await before.getByRole('button', { name: 'T-S0' }).click()
  await expect(nodes).toHaveText('T-S0 → A-S1')
  await expect(before).toHaveCount(0)

  // A second pathway that shares the first steps: branched off, then taken the other way.
  await onward.getByRole('button', { name: 'A-S2' }).click()
  await expect(nodes).toHaveText('T-S0 → A-S1 → A-S2 → A-S3')
  await steps.nth(1).click({ button: 'right' })
  await menu.getByRole('menuitem', { name: 'Branch off here' }).click()
  const second = drawer.getByRole('group', { name: 'Pathway T-S0 → A-S1' })
  await expect(second.locator('.pathway-nodes')).toHaveText('T-S0 → A-S1')
  await second.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: 'A-S3' }).click()
  await expect(drawer.getByRole('group', { name: 'Pathway T-S0 → A-S3' }).locator('.pathway-nodes')).toHaveText(
    'T-S0 → A-S1 → A-S3',
  )
  await expect(nodes).toHaveText('T-S0 → A-S1 → A-S2 → A-S3')

  // T-UI-125, D314: a click on a level of the figure chooses its step; Continue with on a middle
  // step makes a new pathway and keeps this one; All pathways goes back to the list.
  await drawer.getByRole('button', { name: 'Remove pathway T-S0 → A-S3' }).click()
  const level = (name: string) =>
    drawer
      .locator('.drawer-main')
      .getByRole('img', { name: 'Energy profile' })
      .locator('text', { hasText: new RegExp(`^${name}$`) })
  await level('A-S1').click()
  const step = drawer.getByRole('group', { name: 'Step A-S1' })
  await expect(step.locator('.step-panel-head')).toHaveText('A-S1 · step 2 of A')
  await step.getByRole('button', { name: 'Continue with' }).click()
  // The step after this one is not offered again as a way on from it.
  const ways = step.getByRole('group', { name: 'Continue with: choices' })
  await expect(ways.getByRole('button')).toHaveText(['A-S3'])
  await ways.getByRole('button', { name: 'A-S3' }).click()
  await expect(step).toBeVisible()
  await step.getByRole('button', { name: 'All pathways' }).click()
  await expect(step).toHaveCount(0)
  await expect(nodes).toHaveText('T-S0 → A-S1 → A-S2 → A-S3')
  const made = drawer.getByRole('group', { name: 'Pathway T-S0 → A-S3' })
  await expect(made.locator('.pathway-nodes')).toHaveText('T-S0 → A-S1 → A-S3')

  // A right-click on a level opens the step's menu at the pointer; Start before on a step that is
  // not the first likewise makes a new pathway (the one made above goes first, so it is new).
  await made.getByRole('button', { name: 'Remove pathway T-S0 → A-S3' }).click()
  await expect(made).toHaveCount(0)
  await level('A-S3').click({ button: 'right' })
  const lastMenu = page.getByRole('menu', { name: 'Step A-S3' })
  await expect(page.locator('.context-heading')).toHaveText('A-S3 · step 4 of A')
  await lastMenu.getByRole('menuitem', { name: 'Start before' }).click()
  await expect(page.getByRole('menuitem', { name: 'As far back as the arrows lead' })).toHaveCount(0)
  await page.getByRole('menuitem', { name: 'A-S1', exact: true }).click()
  await expect(made.locator('.pathway-nodes')).toHaveText('T-S0 → A-S1 → A-S3')
  await expect(nodes).toHaveText('T-S0 → A-S1 → A-S2 → A-S3')
})

// T-UI-98, D228: an arrow into a group takes the group and the pathway goes on; the step is
// swapped for a member and back; the last step's menu offers an arrow drawn the other way.
test('energy drawer: a pathway goes through a group, and a step is swapped for a member', async ({ page }) => {
  await openDemo(page)
  const made: Record<string, string> = {}
  for (const [i, label] of ['X98', 'g1-98', 'g2-98', 'Y98', 'W98'].entries()) {
    const node = await page.request.post('/api/nodes', { data: { label, pos_x: 240 * i, pos_y: 900 } })
    expect(node.ok()).toBe(true)
    made[label] = (await node.json()).id
  }
  const grouped = await page.request.post('/api/groups/reconnect', {
    data: { member_ids: [made['g1-98'], made['g2-98']], label: 'G98' },
  })
  expect(grouped.ok()).toBe(true)
  made.G98 = (await grouped.json()).id
  for (const [source, target] of [
    ['X98', 'G98'],
    ['G98', 'Y98'],
    ['W98', 'Y98'],
  ]) {
    const edge = await page.request.post('/api/transitions', { data: { source_id: made[source], target_id: made[target] } })
    expect(edge.ok()).toBe(true)
  }
  await page.reload()
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await page.getByRole('list', { name: 'Nodes' }).getByRole('button', { name: /^X98/ }).click()
  await drawer.getByRole('button', { name: 'Start at selected node', exact: true }).click()

  // Not stopped at the group: one arrow leads in to it and one on from it.
  const nodes = drawer.locator('.pathway:not(.lost-path) .pathway-nodes')
  const steps = nodes.locator('button.link')
  await expect(nodes).toHaveText('X98 → G98 → Y98')

  await steps.nth(1).click({ button: 'right' })
  await page.getByRole('menu', { name: 'Step G98' }).getByRole('menuitem', { name: 'Swap for' }).click()
  await expect(page.getByRole('menuitem', { name: 'g1-98', exact: true })).toBeVisible()
  await page.getByRole('menuitem', { name: 'g2-98', exact: true }).click()
  await expect(nodes).toHaveText('X98 → g2-98 → Y98')
  await steps.nth(1).click({ button: 'right' })
  await expect(page.locator('.context-heading')).toContainText('in G98')
  await page.getByRole('menu', { name: 'Step g2-98' }).getByRole('menuitem', { name: 'Swap for' }).click()
  await expect(page.getByRole('menuitem', { name: 'g1-98', exact: true })).toBeVisible()
  await page.getByRole('menuitem', { name: 'G98', exact: true }).click()
  await expect(nodes).toHaveText('X98 → G98 → Y98')

  // W98 → Y98 is drawn into the last step: offered there, against its arrow, as one step.
  await steps.nth(0).click({ button: 'right' })
  const first = page.getByRole('menu', { name: 'Step X98' })
  await expect(first.getByRole('menuitem', { name: 'Move along the axis' })).toBeVisible()
  await expect(first.getByRole('menuitem', { name: 'Start before' })).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(first).toHaveCount(0)
  await steps.nth(2).click({ button: 'right' })
  await page.getByRole('menu', { name: 'Step Y98' }).getByRole('menuitem', { name: 'Continue with' }).click()
  await page.getByRole('menuitem', { name: 'W98', exact: true }).click()
  await expect(nodes).toHaveText('X98 → G98 → Y98 → W98')
})

// T-UI-135, D344: a pathway started from a node is built on the canvas: its steps and arrows are
// marked, "+ Next" takes a way as Continue with does, pointing at a way's button lights its card,
// and the button says the energy the node then has on the profile. None of it is saved.
test('energy drawer: a pathway is built on the canvas', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'Profile and table' }).click()
  const drawer = page.getByLabel('Energy drawer')
  await canvasNode(page, 'T-S0').click()
  await drawer.getByRole('button', { name: 'Start at selected node', exact: true }).click()
  const build = drawer.getByRole('button', { name: /^Build .* on the canvas$/ })
  await expect(build).toHaveAttribute('aria-pressed', 'true')
  const marks = page.locator('.react-flow .build-mark')
  const ring = (label: string) => canvasNode(page, label).locator('.build-ring')
  const next = (label: string) => page.getByRole('button', { name: `Add ${label} as the next step` })
  await expect(ring('T-S0')).toHaveCount(1)
  await expect(next('A-S1')).toBeVisible()

  // A click on a card only selects; its "+ Next" takes the way, on while one arrow leads.
  const nodes = drawer.locator('.pathway-nodes')
  await canvasNode(page, 'B-S1').click()
  await expect(page.getByLabel('Node inspector').locator('.node-head')).toContainText('B-S1')
  await expect(nodes).toHaveText('T-S0')
  await next('B-S1').click()
  await expect(nodes).toHaveText('T-S0 → B-S1 → B-S2 → B-S3')
  await expect(ring('B-S3')).toHaveCount(1)
  await expect(page.locator('.build-line')).toHaveCount(3)
  await expect(ring('A-S1')).toHaveCount(0)

  // Cut back, the way on says it is a transition state and what its energy will be.
  await drawer.getByRole('button', { name: 'Undo step' }).click()
  await drawer.getByRole('button', { name: 'Undo step' }).click()
  const way = drawer.getByRole('group', { name: 'Continue with' }).getByRole('button', { name: /^B-S2/ })
  await expect(way).toHaveText('B-S2 ‡ 17.30')
  await expect(way).toHaveAttribute('title', '‡ ΔG 17.30 kcal/mol relative to T-S0')
  const halo = canvasNode(page, 'B-S2').locator('.build-halo')
  await expect(halo).toHaveCount(0)
  await way.hover()
  await expect(halo).toHaveCount(1)
  await way.click()
  await expect(halo).toHaveCount(0)
  await expect(nodes).toHaveText('T-S0 → B-S1 → B-S2 → B-S3')
  const chart = drawer.locator('.drawer-main').getByRole('img', { name: 'Energy profile' })
  await chart.locator('text', { hasText: /^B-S2/ }).hover()
  await expect(page.getByRole('tooltip')).toContainText('17.30 kcal/mol')

  // The saved image has none of the marks.
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Export image' }).click()
  await page.getByRole('menuitem', { name: 'Whole canvas as SVG' }).click()
  const image = readFileSync(await (await download).path(), 'utf8')
  expect(image).toContain('cnode-label')
  for (const mark of ['build-ring', 'build-halo', 'build-steps']) expect(image).not.toContain(mark)
  // The line under an arrow goes along with the arrow's drawing, but with nothing to draw it by.
  expect(image).toMatch(/<path class="build-mark build-line" d="[^"]*" fill="none" style="--build: [^;"]*;"/)

  await build.click()
  await expect(build).toHaveAttribute('aria-pressed', 'false')
  await expect(marks).toHaveCount(0)
  await build.click()
  await expect(ring('T-S0')).toHaveCount(1)
  await page.reload()
  await expect(nodes).toHaveText('T-S0 → B-S1 → B-S2 → B-S3')
  await expect(build).toHaveAttribute('aria-pressed', 'false')
  await expect(marks).toHaveCount(0)
})
