import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { E2E_DIR, canvasNode, investigationCommand } from './helpers.ts'

// T-MCP-11, D91: what Claude changes through `chembook3d mcp` shows at once, the tab reports
// what is selected, and a delete Claude asks for happens only on the user's Confirm. Claude is
// played here by requests carrying its client name, as the MCP server sends them.
const CLAUDE = { 'X-Chembook-Client': 'claude' }

// The backend integration test exercises the real receipt and SSH transport. Here the
// browser receives a pending review and sends the user's decision through the dialog.
test('review the generated Gaussian input before submitting', async ({ page }) => {
  const folder = join(E2E_DIR, `hpc-review-${Date.now()}`)
  await page.request.post('/api/investigations', { data: { folder, name: 'HPC review' } })
  const preview = '%chk=water\n#p HF/STO-3G Opt\n\nWater\n\n0 1\nO 0 0 0\n'
  await page.route('**/api/live?**', async (route) => {
    if (new URL(route.request().url()).searchParams.has('since')) return route.continue()
    const response = await route.fetch()
    const live = await response.json()
    await route.fulfill({ json: { ...live, confirmations: [{
      id: 'local-review', action: 'submit_prepared_job', summary: '1 node, 40 cores, 24 h',
      preview, reason: '', status: 'pending', seconds_left: 60,
    }] } })
  })
  let confirmed = false
  await page.route('**/api/confirmations/local-review/answer', async (route) => {
    confirmed = route.request().postDataJSON().confirm === true
    await route.fulfill({ json: { status: 'done' } })
  })
  await page.goto('/')
  const dialog = page.getByRole('dialog', { name: 'Submit the prepared Gaussian job?' })
  await expect(dialog).toContainText('1 node, 40 cores, 24 h')
  await dialog.getByText('Review Gaussian input').click()
  await expect(dialog.locator('pre')).toHaveText(preview, { useInnerText: false })
  expect(confirmed).toBe(false)
  await dialog.getByRole('button', { name: 'Submit job' }).click()
  await expect.poll(() => confirmed).toBe(true)
})

// D303d (Q133 c): a request with named choices; the user picks one, Claude's suggestion is
// only shown, and Confirm waits for the pick.
test('the user picks one of the ways a Claude request offers', async ({ page }) => {
  const folder = join(E2E_DIR, `choices-${Date.now()}`)
  await page.request.post('/api/investigations', { data: { folder, name: 'Choices' } })
  await page.route('**/api/live?**', async (route) => {
    if (new URL(route.request().url()).searchParams.has('since')) return route.continue()
    const response = await route.fetch()
    const live = await response.json()
    await route.fulfill({ json: { ...live, confirmations: [{
      id: 'scan-top', action: 'saga_exception', summary: 'Pick one of two ways', reason: 'It passed its top',
      status: 'pending', seconds_left: 60, suggested: 'stop', choices: [
        { value: 'keep_running', label: 'Keep the scan running', consequence: 'The scan goes on.' },
        { value: 'stop', label: 'Stop the scan and salvage it', consequence: 'The scan stops.' },
      ],
    }] } })
  })
  let sent: { confirm?: boolean; choice?: string } = {}
  await page.route('**/api/confirmations/scan-top/answer', async (route) => {
    sent = route.request().postDataJSON()
    await route.fulfill({ json: { status: 'done' } })
  })
  await page.goto('/')
  const dialog = page.getByRole('dialog', { name: 'Allow an exception to the Saga job order?' })
  await expect(dialog).toContainText('Stop the scan and salvage it (Claude suggests this)')
  await expect(dialog).toContainText('The scan goes on.')
  const confirm = dialog.getByRole('button', { name: 'Confirm' })
  await expect(confirm).toBeDisabled()
  await dialog.getByRole('radio', { name: /Keep the scan running/ }).check()
  await confirm.click()
  await expect.poll(() => sent).toEqual({ confirm: true, choice: 'keep_running' })
})

test.afterEach(async ({ request }) => {
  await request.post('/api/investigations/close')
})

test('Claude works in the open investigation, and deletes only when confirmed', async ({ page }) => {
  const folder = join(E2E_DIR, `claude-${Date.now()}`)
  await page.request.post('/api/investigations', { data: { folder, name: 'Claude' } })
  await page.goto('/')
  await expect(page.locator('header .investigation')).toHaveText('Claude')

  // A change made elsewhere appears without reloading the page.
  const made = await page.request.post('/api/nodes', { data: { label: 'From Claude', pos_x: 0, pos_y: 0 }, headers: CLAUDE })
  const node = (await made.json()) as { id: string }
  await expect(canvasNode(page, 'From Claude')).toBeVisible()
  await page.request.patch(`/api/nodes/${node.id}`, { data: { label: 'Renamed by Claude' }, headers: CLAUDE })
  await expect(canvasNode(page, 'Renamed by Claude')).toBeVisible()

  // What is selected is what Claude reads as "this node".
  await canvasNode(page, 'Renamed by Claude').click()
  await expect
    .poll(async () => ((await (await page.request.get('/api/selection')).json()) as { nodes: { label: string }[] }).nodes)
    .toEqual([expect.objectContaining({ label: 'Renamed by Claude' })])

  const ask = () =>
    page.request.post('/api/confirmations', {
      data: { action: 'delete_node', params: { node_id: node.id }, reason: 'It duplicates INT2.' },
      headers: CLAUDE,
    })

  // D323: the question is over a window already open, and Escape answers only it.
  await investigationCommand(page, 'Basis sets')
  const basis = page.getByRole('dialog', { name: /basis/i })
  await expect(basis).toBeVisible()
  await ask()
  const question = page.getByRole('dialog', { name: 'Claude asks to delete' })
  await question.getByRole('button', { name: 'Refuse' }).click()
  await expect(question).toHaveCount(0)
  await ask()
  await expect(question).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(question).toHaveCount(0)
  await expect(basis).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(basis).toHaveCount(0)

  // Refused: nothing changes.
  await ask()
  let dialog = page.getByRole('dialog', { name: 'Claude asks to delete' })
  await expect(dialog).toContainText('Delete node “Renamed by Claude”.')
  await expect(dialog).toContainText("Claude's reason: It duplicates INT2.")
  await dialog.getByRole('button', { name: 'Refuse' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(canvasNode(page, 'Renamed by Claude')).toBeVisible()

  // Confirmed: the app deletes it, and the history says Claude did.
  await ask()
  dialog = page.getByRole('dialog', { name: 'Claude asks to delete' })
  await dialog.getByRole('button', { name: 'Confirm' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(canvasNode(page, 'Renamed by Claude')).toHaveCount(0)
  await page.getByRole('button', { name: 'History', exact: true }).click()
  await expect(page.locator('.history-view .badge', { hasText: 'claude' }).first()).toBeVisible()
})
