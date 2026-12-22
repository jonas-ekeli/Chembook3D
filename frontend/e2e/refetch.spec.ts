import { expect, test } from '@playwright/test'
import { openDemo, pageSettled } from './helpers.ts'

// After a change, the app fetches the energy view once (it was fetched twice, the first answer
// dropped), and the investigation's history only while History is shown. The closed energy
// drawer asks for no numbers and no ways on.

test('a change fetches the energy view once, and the history only when shown', async ({ page }) => {
  await openDemo(page)
  // A saved profile with a pathway, for the drawer to have something to ask about.
  const demo = await (await page.request.get('/api/canvas')).json()
  const ids = ['T-S0', 'A-S1'].map((label) => demo.nodes.find((n: { label: string }) => n.label === label).id)
  const profile = await page.request.post('/api/energy-profiles', {
    data: { name: 'One', paths: [{ ids, branch_id: null }] },
  })
  expect(profile.ok()).toBe(true)
  const drawerAsked: string[] = []
  const drawerPaths = ['/api/energies/profile', '/api/energies/table', '/api/pathways/extend']
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (drawerPaths.includes(path)) drawerAsked.push(path)
  })
  const read = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/energy-profiles')
  await page.reload()
  await (await read).finished()
  await expect(page.getByRole('group', { name: 'Node T-S0', exact: true })).toBeVisible()
  await pageSettled(page)
  const asked: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (['/api/canvas', '/api/history', '/api/energies/view'].includes(path)) asked.push(path)
  })
  const count = (path: string) => asked.filter((p) => p === path).length

  // A change made elsewhere (as Claude's are) reloads the open tab.
  const canvas = await (await page.request.get('/api/canvas')).json()
  const node = canvas.nodes.find((n: { label: string }) => n.label === 'T-S0')
  const answered = (path: string) => page.waitForResponse((r) => new URL(r.url()).pathname === path)
  const reloaded = answered('/api/canvas')
  const options = answered('/api/energies/options')
  const changed = await page.request.patch(`/api/nodes/${node.id}`, { data: { notes: `${node.notes} ` } })
  expect(changed.ok()).toBe(true)
  await reloaded
  await expect.poll(() => count('/api/energies/view')).toBe(1)
  // A second fetch came once the options had arrived; it would have been asked for by now.
  await (await options).finished()
  await pageSettled(page)
  expect(count('/api/energies/view')).toBe(1)
  expect(count('/api/history')).toBe(0)
  expect(drawerAsked).toEqual([])
  await page.getByRole('button', { name: 'Profile and table' }).click()
  for (const path of drawerPaths) await expect.poll(() => drawerAsked).toContain(path)

  await page.getByRole('button', { name: 'History', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Investigation history' })).toBeVisible()
  await expect.poll(() => count('/api/history')).toBe(1)

  await page.request.patch(`/api/nodes/${node.id}`, { data: { notes: node.notes } })
  await expect.poll(() => count('/api/history')).toBe(2) // shown, so fetched again
})
