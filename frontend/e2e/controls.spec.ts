import { expect, test } from '@playwright/test'
import { openDemo } from './helpers.ts'

// T-UI-51, D174 (UI5): one button and field system. Labels stay on one line at a 1280 px window,
// the canvas tools are icon and short label with the full name kept, a destructive button has
// the normal border, and keyboard focus shows a ring.

test.use({ viewport: { width: 1280, height: 800 } })

test('buttons keep one line, the canvas tools are short, focus shows a ring', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('group', { name: 'Node A-S2', exact: true }).click()
  const head = page.locator('.node-head')
  await expect(head.getByRole('heading', { name: 'A-S2' })).toBeVisible()

  // One line each: as high as a control (30 px), however long the label.
  const buttons = [
    head.getByRole('button', { name: 'Use as energy reference' }),
    head.getByRole('button', { name: 'Import onto node…' }),
    head.getByRole('button', { name: 'More node actions' }),
    page.getByRole('button', { name: 'Fit to selection' }),
    page.getByRole('button', { name: 'Export image ▾' }),
  ]
  for (const button of buttons) expect((await button.boundingBox())!.height).toBeLessThanOrEqual(30.5)
  expect((await head.getByRole('heading', { name: 'A-S2' }).boundingBox())!.height).toBeLessThan(30)

  // The canvas tools: an icon and a short label; the full name in the tooltip.
  const fit = page.getByRole('button', { name: 'Fit to selection' })
  await expect(fit).toHaveText('Fit')
  await expect(fit).toHaveAttribute('title', 'Fit to selection')
  await expect(page.getByRole('button', { name: 'Export image ▾' })).toHaveText('Export')

  // React Flow's zoom in, zoom out and fit view keep their icons (D297 fix: React Flow 13's
  // layered styles lost to the button system's padding, which squeezed the icons to nothing).
  for (const name of ['Zoom In', 'Zoom Out', 'Fit View']) {
    const icon = await page.locator('.react-flow__controls').getByRole('button', { name }).locator('svg').boundingBox()
    expect(icon!.width).toBeGreaterThan(8) // the minus is a bar 2 px high
  }

  // Destructive: red text on the border every button has (D179: Delete node is in the ⋯ menu,
  // and its confirmation has the destructive button beside Cancel).
  await head.getByRole('button', { name: 'More node actions' }).click()
  await page.getByRole('menuitem', { name: 'Delete node' }).click()
  const confirm = page.getByRole('dialog', { name: 'Delete node?' })
  const border = (name: string) =>
    confirm.getByRole('button', { name, exact: true }).evaluate((element) => getComputedStyle(element).borderTopColor)
  expect(await border('Delete')).toBe(await border('Cancel'))
  await confirm.getByRole('button', { name: 'Cancel' }).click()

  // Keyboard focus: the accent ring.
  await fit.focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await expect(fit).toBeFocused()
  await expect(fit).toHaveCSS('box-shadow', /0px 0px 0px 3px$/)
})
