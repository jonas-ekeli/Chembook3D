import { mkdir, readFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { E2E_DIR, newInvestigation, nameCustom, investigationCommand, deferred, pageSettled } from './helpers.ts'

const FIXTURES = resolve(import.meta.dirname, '..', '..', 'tests', 'fixtures', 'gaussian')
// Synthetic --Link1-- chains with a custom basis set, written by global-setup.ts
const CUSTOM = join(E2E_DIR, 'gaussian')

function elementsRow(dialog: ReturnType<Page['getByRole']>, element: string) {
  return dialog.getByRole('row').filter({ has: dialog.page().getByLabel(`Include ${element}`, { exact: true }) })
}

test('import a Gaussian TS job, then a single point onto it', async ({ page }) => {
  await newInvestigation(page, 'Import test')

  // WF-04, FR-IMP-05: the preview shows every step and asks for the custom names first.
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(CUSTOM, 'MeI_TS.out'))
  const steps = dialog.getByRole('table', { name: 'Job steps' })
  await expect(steps.getByRole('row')).toHaveCount(6)
  await expect(steps.getByRole('row').nth(4)).toContainText('TS optimization')
  await expect(dialog.getByRole('button', { name: 'Import', exact: true })).toBeDisabled()
  await nameCustom(dialog, 'Name for the custom basis set', 'modDZ')
  await nameCustom(dialog, 'Name for the custom dispersion', 'GD3MBJ')
  await expect(steps.getByRole('row').nth(5)).toContainText('Gaussian PBEPBE-GD3MBJ/modDZ')
  await dialog.getByLabel('Origin device').fill('cluster')
  await dialog.getByLabel('Origin device').blur()
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()

  const inspector = page.getByLabel('Node inspector')
  await expect(inspector.getByRole('heading', { name: 'MeI_TS' })).toBeVisible()
  await expect(inspector.getByText('Formula: CH3I')).toBeVisible()
  const calculations = inspector.getByRole('list', { name: 'Calculations' })
  await expect(calculations.getByRole('listitem')).toHaveCount(2)
  await expect(calculations).toContainText('1 imag.')

  // FR-FILE-02: the file's origin is kept with the copy.
  await calculations.getByRole('button', { name: /Frequency/ }).click()
  await expect(inspector.getByLabel('Device or server')).toHaveValue('cluster')
  await expect(inspector.getByRole('link', { name: 'Download copy' })).toBeVisible()

  // T-IMP-04 with a separate file: the composite level SP // opt; the dispersion is recognised.
  await inspector.getByRole('button', { name: 'Import onto node…' }).click()
  await dialog.getByLabel('Upload a file').setInputFiles(join(CUSTOM, 'MeI_TS_QZ.out'))
  await expect(dialog.getByText('recognised as GD3MBJ')).toBeVisible()
  await nameCustom(dialog, 'Name for the custom basis set', 'modQZ')
  await expect(dialog.getByRole('table', { name: 'Job steps' })).toContainText(
    'Gaussian PBEPBE-GD3MBJ/modQZ // Gaussian PBEPBE-GD3MBJ/modDZ',
  )
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  await expect(calculations.getByRole('listitem')).toHaveCount(3)
  await expect(calculations).toContainText('modQZ // Gaussian PBEPBE-GD3MBJ/modDZ')
  await expect(page.getByRole('list', { name: 'Nodes' }).getByRole('listitem')).toHaveCount(1)
})

test('a saved basis set can be inspected and downloaded', async ({ page }) => {
  // D94
  await newInvestigation(page, 'Basis set test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const importer = page.getByRole('dialog')
  await importer.getByLabel('Upload a file').setInputFiles(join(CUSTOM, 'MeI_TS.out'))
  await nameCustom(importer, 'Name for the custom basis set', 'modDZ')
  await nameCustom(importer, 'Name for the custom dispersion', 'GD3MBJ')
  await importer.getByRole('button', { name: 'Import', exact: true }).click()
  const inspector = page.getByLabel('Node inspector')
  await expect(inspector.getByRole('heading', { name: 'MeI_TS' })).toBeVisible()

  // from the calculation: its custom basis set opens in the dialog
  await inspector.getByRole('list', { name: 'Calculations' }).getByRole('button', { name: /Frequency/ }).click()
  await inspector.getByRole('button', { name: 'modDZ', exact: true }).click()
  let dialog = page.getByRole('dialog', { name: 'Custom basis sets' })
  const elements = dialog.getByRole('table', { name: 'Elements' })
  await expect(elements.getByRole('row')).toHaveCount(4)
  await expect(elements.getByRole('row').nth(3)).toContainText('(3s2p)/[1s1p]')
  await expect(elements.getByRole('row').nth(3)).toContainText('28 core electrons')
  await dialog.getByRole('button', { name: 'Close' }).click()

  // from the investigation menu, with every function and the file
  await investigationCommand(page, 'Basis sets')
  dialog = page.getByRole('dialog', { name: 'Custom basis sets' })
  await expect(dialog.getByRole('list', { name: 'Saved basis sets' })).toContainText('H C I')
  await elementsRow(dialog, 'I').getByRole('button', { name: 'Show functions' }).click()
  await expect(dialog.getByLabel('I functions')).toContainText('I-ECP     3     28')
  await dialog.getByLabel('Include I').uncheck()
  await expect(dialog).toContainText('H C; use with Gen.')
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    dialog.getByRole('button', { name: 'Download Gaussian file (.gbs)' }).click(),
  ])
  expect(file.suggestedFilename()).toBe('modDZ.gbs')
  const text = await readFile(await file.path(), 'utf-8')
  expect(text).toContain('! Elements: H C\n')
  expect(text).not.toContain('ECP')

  // the node link selects the node and closes the dialog
  await dialog.getByRole('button', { name: 'MeI_TS' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(inspector.getByRole('heading', { name: 'MeI_TS' })).toBeVisible()
})

test('an open-shell calculation shows its spin expectation value', async ({ page }) => {
  // D162, T-IMP-48: ORCA's <S**2> of the doublet cation, with S(S+1); 3.8 % off, so no W-SPIN.
  await newInvestigation(page, 'Spin test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, '..', 'orca', 'dvb_sp_un_dft.out'))
  await expect(dialog.getByRole('table', { name: 'Job steps' })).toContainText('ORCA B3LYP')
  await expect(dialog.getByText('W-SPIN')).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  const inspector = page.getByLabel('Node inspector')
  const calculations = inspector.getByRole('list', { name: 'Calculations' })
  await calculations.getByRole('button', { name: /Single point/ }).click()
  const spin = inspector.getByLabel('Spin expectation value')
  await expect(spin).toContainText('0.7782')
  await expect(spin).toContainText('S(S+1) = 0.7500')
  await expect(spin).not.toContainText('spin contaminated')
})

test('a frequency job names the model of its printed G and its scale factor', async ({ page }) => {
  // D163, T-IMP-52: ORCA's printed G is Grimme's quasi-RRHO; the energy view says so beside G.
  await newInvestigation(page, 'G model test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, '..', 'orca', 'dvb_ir.out'))
  await expect(dialog.getByRole('table', { name: 'Job steps' })).toContainText('ORCA B3LYP')
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  const inspector = page.getByLabel('Node inspector')
  const calculations = inspector.getByRole('list', { name: 'Calculations' })
  await calculations.getByRole('button', { name: /Frequency/ }).click()
  await expect(inspector.getByLabel('Model of the printed G')).toContainText("ORCA's qRRHO")
  await expect(inspector.getByLabel('Frequency scale factor')).toHaveText('1 (unscaled)')
  await page.getByLabel('Energy type').selectOption('G')
  const badge = page.getByRole('group', { name: 'Energy view' }).getByLabel('Model of the printed G')
  await expect(badge).toHaveText('qRRHO')
  await expect(badge).toHaveAttribute('title', /ORCA's qRRHO/)
})

test('cancelling an import writes nothing', async ({ page }) => {
  // T-IMP-07
  await newInvestigation(page, 'Cancel test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, 'aminationTS-full-unfrz-c1_sp_tzpop.log'))
  await expect(dialog.getByLabel('Import preview')).toBeVisible()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByText('No nodes yet.')).toBeVisible()
  await page.getByRole('button', { name: 'History' }).click()
  await expect(page.getByText('No changes recorded yet.')).toBeVisible()
})

test('a late preview answer does not undo a name given after it', async ({ page }) => {
  // Naming the basis set and then the dispersion sends two previews; if the first answers last,
  // the dispersion used to show as unnamed again (seen on the Windows runners).
  await newInvestigation(page, 'Preview order test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(CUSTOM, 'MeI_TS.out'))
  const steps = dialog.getByRole('table', { name: 'Job steps' })
  await expect(steps.getByRole('row')).toHaveCount(6)
  // The first preview is held back until the second has answered and its answer is drawn.
  const held = deferred()
  let first = true
  await page.route('**/preview', async (route) => {
    if (first) {
      first = false
      await held.promise
    }
    await route.continue()
  })
  await nameCustom(dialog, 'Name for the custom basis set', 'modDZ')
  await nameCustom(dialog, 'Name for the custom dispersion', 'GD3MBJ')
  const named = steps.getByRole('row').nth(5)
  await expect(named).toContainText('Gaussian PBEPBE-GD3MBJ/modDZ')
  const late = page.waitForResponse((response) => response.url().endsWith('/preview'))
  held.resolve()
  await (await late).finished()
  await pageSettled(page)
  await expect(named).toContainText('Gaussian PBEPBE-GD3MBJ/modDZ')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
})

test('the file browser starts where the last file was picked and filters by name', async ({ page }) => {
  // D78
  await newInvestigation(page, 'Browser test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  const path = dialog.getByLabel('Folder path')
  const files = dialog.getByRole('list', { name: 'Files' })
  // wait for the first listing, so it cannot replace the folder typed below
  await expect(path).not.toHaveValue('')
  // Enter in the path goes there, and an empty folder says so.
  const empty = join(E2E_DIR, 'nothing-here')
  await mkdir(empty, { recursive: true })
  await path.fill(empty)
  await path.press('Enter')
  await expect(files).toContainText('No files or folders here.')
  await path.fill(CUSTOM)
  await dialog.getByRole('button', { name: 'Go' }).click()
  await expect(files.getByRole('listitem')).toHaveCount(3)

  const filter = dialog.getByLabel('Filter by name')
  await filter.fill('qz')
  await expect(files.getByRole('listitem')).toHaveCount(1)
  await expect(files).toContainText('MeI_TS_QZ.out')
  await filter.fill('SPQZ')
  await expect(files).toContainText('No names here match “SPQZ”.')
  // with * or ? the pattern must match the whole name, as in a Linux shell
  await filter.fill('mei_*.OUT')
  await expect(files.getByRole('listitem')).toHaveCount(3)
  await filter.fill('*_qz*')
  await expect(files.getByRole('listitem')).toHaveCount(1)
  await filter.fill('MeI_TS?out')
  await expect(files.getByRole('listitem')).toHaveCount(1)
  await expect(files).toContainText('MeI_TS.out')
  await filter.fill('MeI')
  await expect(files.getByRole('listitem')).toHaveCount(3)
  await filter.fill('MeI*')
  await expect(files.getByRole('listitem')).toHaveCount(3)
  await filter.fill('*MeI')
  await expect(files).toContainText('No names here match “*MeI”.')
  // Escape clears the filter and leaves the dialog open
  await filter.press('Escape')
  await expect(filter).toHaveValue('')
  await expect(files.getByRole('listitem')).toHaveCount(3)

  await filter.fill('QZ')
  await files.getByRole('button', { name: /MeI_TS_QZ\.out/ }).click()
  await expect(dialog.getByLabel('Import preview')).toBeVisible()
  await dialog.getByRole('button', { name: 'Cancel' }).click()

  // Opened again, it starts in that folder with an empty filter.
  await page.getByRole('button', { name: 'Import file…' }).click()
  await expect(path).toHaveValue(CUSTOM)
  await expect(filter).toHaveValue('')
  await expect(files.getByRole('listitem')).toHaveCount(3)
  await dialog.getByRole('button', { name: 'Cancel' }).click()
})

test('an import is undone from the node history', async ({ page }) => {
  // D102, T-IMP-18
  await newInvestigation(page, 'Undo test')
  await page.getByRole('button', { name: 'Import file…' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, 'aminationTS-full-unfrz-c1.log'))
  await expect(dialog.getByLabel('Import preview')).toBeVisible()
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  const inspector = page.getByLabel('Node inspector')
  const calculations = inspector.getByRole('list', { name: 'Calculations' })
  await expect(calculations.getByRole('listitem')).toHaveCount(2)

  await inspector.getByRole('button', { name: 'Import onto node…' }).click()
  await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, 'aminationTS-full-unfrz-c1_sp_tzpop.log'))
  await expect(dialog.getByLabel('Import preview')).toBeVisible()
  await dialog.getByRole('button', { name: 'Import', exact: true }).click()
  await expect(calculations.getByRole('listitem')).toHaveCount(3)

  // The newest line is the single point's; undoing it leaves the TS job as it was.
  const history = inspector.getByRole('list', { name: 'History' })
  await history.getByRole('button', { name: 'Undo import' }).first().click()
  const undo = page.getByRole('dialog', { name: 'Undo import?' })
  await expect(undo).toContainText('Removes 1 calculation (single point)')
  await undo.getByRole('button', { name: 'Undo import' }).click()
  await expect(undo).toHaveCount(0)
  await expect(calculations.getByRole('listitem')).toHaveCount(2)
  await expect(history).toContainText('Undid the import of aminationTS-full-unfrz-c1_sp_tzpop.log')

  // Undoing the import that made the node deletes it, naming the saved profile it is on (D321).
  const [made] = (await (await page.request.get('/api/nodes')).json()) as { id: string }[]
  const paths = [{ ids: [made.id], branch_id: null, shown: true }]
  expect((await page.request.post('/api/energy-profiles', { data: { name: 'Cycle', paths } })).ok()).toBe(true)
  await history.getByRole('button', { name: 'Undo import' }).first().click()
  await expect(undo).toContainText('The energy profile “Cycle” loses “aminationTS-full-unfrz-c1”')
  await expect(undo).toContainText('Deletes the node it made: “aminationTS-full-unfrz-c1”')
  await undo.getByRole('button', { name: 'Undo import' }).click()
  await expect(page.getByText('No nodes yet.')).toBeVisible()
  await page.getByRole('button', { name: 'History' }).click()
  await expect(page.getByRole('list', { name: 'History' })).toContainText(
    'Undid the import of aminationTS-full-unfrz-c1.log',
  )
})

test('a file without coordinates is attached to the node chosen in the preview', async ({ page }) => {
  await newInvestigation(page, 'Onto test')
  const dialog = page.getByRole('dialog')
  const importButton = dialog.getByRole('button', { name: 'Import', exact: true })
  const pick = async (name: string) => {
    await page.getByRole('button', { name: 'Import file…' }).click()
    await dialog.getByLabel('Upload a file').setInputFiles(join(FIXTURES, '..', 'xtb', name))
  }
  await pick('dvb_opt.out')
  await importButton.click()
  await expect(dialog).toHaveCount(0)
  // The same file again is a possible duplicate; as a node of its own it gets its own place,
  // and the canvas shows it.
  await pick('dvb_opt.out')
  await dialog.getByRole('radio', { name: 'Create a new node' }).check()
  await dialog.getByLabel('Node label').fill('copy')
  await importButton.click()
  await expect(dialog).toHaveCount(0)
  const nodes = (await (await page.request.get('/api/nodes')).json()) as { pos_x: number; pos_y: number }[]
  expect(new Set(nodes.map((n) => `${n.pos_x},${n.pos_y}`)).size).toBe(2)
  await expect(page.locator('.cnode', { hasText: 'copy' })).toBeInViewport()

  // An xTB single point prints no coordinates: the reason stands beside Import.
  await pick('dvb_sp.out')
  const needed = dialog.getByRole('list', { name: 'Needed before import' })
  await expect(needed).toContainText('the node it was run on')
  await expect(needed).toBeInViewport()
  await expect(importButton).toBeDisabled()
  const onto = dialog.getByLabel('Import onto')
  await onto.selectOption({ label: 'copy' })
  await expect(page.getByRole('dialog', { name: 'Import onto “copy”' })).toBeVisible()
  await expect(needed).toHaveCount(0)
  await importButton.click()
  const inspector = page.getByLabel('Node inspector')
  await expect(inspector.getByRole('heading', { name: 'copy' })).toBeVisible()
  await expect(inspector.getByRole('list', { name: 'Calculations' }).getByRole('listitem')).toHaveCount(2)
})
