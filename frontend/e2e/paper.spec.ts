import { mkdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { canvasNode, E2E_DIR, openDemo } from './helpers.ts'

// D343, FR-PANEL-17, FR-PANEL-18, T-UI-134: what a paper reports is shown as the paper's on the
// card, the node panel and beside the user's own energies; "Build mechanism from a paper…" types
// /build-from-paper with the chosen files.

/** Records 18.4 for A-S1 against T-S0, as Claude's record_reported_energies does. */
async function record(page: Page) {
  const canvas = (await (await page.request.get('/api/canvas')).json()) as { nodes: { id: string; label: string }[] }
  const id = (label: string) => canvas.nodes.find((node) => node.label === label)!.id
  const made = await page.request.post('/api/reported-energies', {
    data: {
      citation: 'Smith, J. 2024',
      doi: '10.1000/demo',
      level: 'M06-L/def2-TZVP',
      energy_type: 'G',
      zero: 'INT1',
      values: [
        { node_id: id('T-S0'), name: 'INT1', printed: '0.0', is_zero: true },
        { node_id: id('A-S1'), name: 'TS1', printed: '18.4', from_picture: true },
      ],
    },
  })
  expect(made.ok()).toBeTruthy()
}

test('Reported values show on the card and panel, can be corrected, and stand beside own ones', async ({ page }) => {
  await openDemo(page)
  await record(page)
  const card = canvasNode(page, 'A-S1')
  await expect(card).toContainText('paper 18.4 kcal/mol')

  await card.click()
  const section = page.getByRole('region', { name: 'Reported in papers' })
  await expect(section).toContainText('M06-L/def2-TZVP')
  await expect(section).toContainText('read from a figure, check it')
  await expect(section.getByRole('link', { name: '10.1000/demo' })).toHaveAttribute('href', 'https://doi.org/10.1000/demo')
  await section.getByRole('button', { name: 'Correct…' }).click()
  await section.getByLabel('Printed number').fill('18.9')
  await section.getByRole('button', { name: 'Save' }).click()
  await expect(section).toContainText('corrected by you')
  await expect(card).toContainText('paper 18.9 kcal/mol')
  await expect(page.getByRole('region', { name: 'Node history' })).toContainText(
    'Reported by papers: corrected ΔG of “TS1” 18.4 kcal/mol (Smith, J. 2024) to 18.9',
  )

  await page.getByRole('button', { name: /^Analyses/ }).click()
  await page.getByRole('button', { name: 'Smith, J. 2024' }).click()
  const table = page.getByRole('table', { name: 'Reported and own energies' })
  await expect(table.getByRole('columnheader', { name: /^Paper/ })).toContainText('M06-L/def2-TZVP')
  await expect(table.getByRole('columnheader', { name: /^Yours/ })).toContainText('relative to T-S0')
  // The paper's value and the demo's own, side by side; no third column of differences.
  await expect(table.getByRole('row', { name: /TS1/ }).getByRole('cell')).toHaveText([
    'TS1',
    'A-S1',
    /18\.9/,
    /−3\.2/,
  ])
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Export CSV' }).click()
  expect((await download).suggestedFilename()).toBe('reported-energies.csv')
})

test('Build mechanism from a paper types the files and the part into the panel', async ({ page }) => {
  const folder = join(E2E_DIR, `paper-${Date.now()}`)
  const files = join(E2E_DIR, `my papers ${Date.now()}`)
  mkdirSync(files, { recursive: true })
  const paper = join(files, 'paper.pdf')
  for (const name of ['paper.pdf', 'si.xyz', 'raw.docx']) writeFileSync(join(files, name), '')
  expect((await page.request.post('/api/investigations', { data: { folder, name: 'From a paper' } })).ok()).toBeTruthy()
  await page.goto('/')
  await expect(page.locator('.investigation')).toHaveText('From a paper')

  await page.getByRole('button', { name: 'Claude', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Claude' })
  await panel.getByRole('button', { name: 'More for Claude' }).click()
  await page.getByRole('menuitem', { name: 'Build mechanism from a paper…' }).click()
  const start = page.getByRole('dialog', { name: 'Build mechanism from a paper' })
  await expect(start.getByLabel('Longest local job Claude may start')).toHaveValue(String(4 * 3600))
  await start.getByLabel('Paper', { exact: true }).fill(paper)

  // The supporting file from the file list, opened at the paper's folder; Word is not offered.
  await start.getByRole('button', { name: 'Add a file…' }).click()
  const chooser = page.getByRole('dialog', { name: 'Add supporting information' })
  await expect(chooser.getByRole('button', { name: /paper\.pdf/ })).toBeVisible()
  await expect(chooser.getByRole('button', { name: /raw\.docx/ })).toHaveCount(0)
  await chooser.getByRole('button', { name: /si\.xyz/ }).click()
  await start.getByLabel('Which part (optional)').fill('Figure 4')
  const typed = `/build-from-paper "${paper}" "${join(files, 'si.xyz')}" --part "Figure 4"`
  await expect(start).toContainText(typed)
  await start.getByRole('button', { name: 'Start…' }).click()
  const warning = page.getByRole('dialog', { name: 'Let Claude work on its own?' })
  await warning.getByRole('button', { name: 'Make a playground and start' }).click()
  await expect(panel.getByTestId('claude-terminal')).toContainText(`Fake Claude got: ${typed}`)
  await panel.getByRole('button', { name: 'Stop', exact: true }).click()
})
