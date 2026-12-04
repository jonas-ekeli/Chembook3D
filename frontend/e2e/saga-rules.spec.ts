import { expect, test } from '@playwright/test'
import { openDemo } from './helpers.ts'

// D306, A223, T-UI-123: the Standing rules part of the Saga tab: set a rule, see it listed as
// active with the form disabled, end it, then set another.
test('set a standing rule for Saga, see it active, end it', async ({ page }) => {
  await openDemo(page)
  await page.getByRole('button', { name: 'HPC', exact: true }).click()
  const rules = page.locator('aside.claude-panel').getByTestId('saga-rules')
  await rules.getByText('Standing rules').click()
  await expect(rules).toContainText('Only you can set or end it here, and every use is recorded')
  const form = rules.getByRole('form', { name: 'Set a standing rule' })
  await expect(form.getByLabel('Stop the scan and salvage it')).toBeChecked()
  await expect(form.getByLabel(/^Hours/)).toHaveValue('24')
  await expect(form.getByLabel(/^Uses/)).toHaveValue('2')

  await form.getByLabel('Keep the scan running, from a snapshot').check()
  await form.getByLabel(/^Hours/).fill('200')
  await expect(form.getByRole('button', { name: 'Set rule' })).toBeDisabled()
  await form.getByLabel(/^Hours/).fill('12')
  await form.getByLabel(/^Uses/).fill('3')
  await form.getByRole('button', { name: 'Set rule' }).click()

  const list = rules.getByRole('list', { name: 'Standing rules' })
  await expect(list.getByRole('listitem')).toHaveCount(1)
  await expect(list).toContainText('Active')
  await expect(list).toContainText('Keep the scan running, from a snapshot')
  await expect(list).toContainText('0 of 3 uses')
  await expect(form.getByRole('button', { name: 'Set rule' })).toBeDisabled()
  await expect(form.getByLabel(/^Hours/)).toBeDisabled()
  await expect(form).toContainText('A rule is active; end it to set another.')
  await page.screenshot({ path: process.env.E2E_SHOT ?? 'test-results/standing-rules.png' })

  await list.getByRole('button', { name: 'End rule' }).click()
  await expect(list).toContainText('Ended by you')
  await expect(list.getByRole('button', { name: 'End rule' })).toHaveCount(0)
  await expect(form.getByRole('button', { name: 'Set rule' })).toBeEnabled()
  await form.getByRole('button', { name: 'Set rule' }).click()
  await expect(list.getByRole('listitem').first()).toContainText('Active')
})
