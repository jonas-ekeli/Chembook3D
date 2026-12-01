import { expect, test, type Locator, type Page } from '@playwright/test'
import { openDemo } from './helpers.ts'

// T-UI-63, D187: the app stays locked to the window. Every pane scrolls on its own and the page
// is never taller than the window, so the wheel anywhere leaves the page at the top.

test.use({ viewport: { width: 1100, height: 600 } })

/** How far the page itself could scroll, and how far it has. */
function pageScroll(page: Page) {
  return page.evaluate(() => ({
    extra: document.scrollingElement!.scrollHeight - window.innerHeight,
    top: window.scrollY,
  }))
}

// The wheel events the page has had, counted by a listener added as the page loads: one added
// just before a wheel may not be known yet to the part of the browser that scrolls, which then
// does not pass the wheel to the page at all.
const wheels = (page: Page) => page.evaluate(() => (window as unknown as { wheels?: number }).wheels ?? 0)

async function wheelOver(page: Page, target: Locator) {
  // Outside the window the wheel would reach nothing at all.
  await expect(target).toBeInViewport()
  const box = (await target.boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + Math.min(box.height / 2, 20))
  const before = await wheels(page)
  await page.mouse.wheel(0, 2000)
  // The page has had the wheel and done what it does with it before reading the scroll.
  await expect.poll(() => wheels(page)).toBe(before + 1)
  const t0 = Date.now()
  const settled = page
    .evaluate(() => new Promise<string>((resolve) => requestAnimationFrame(() => requestIdleCallback(() => resolve('idle')))))
    .catch((e: Error) => 'error ' + e.message)
  const late = new Promise<string>((resolve) => setTimeout(() => resolve('late'), 6000))
  const how = await Promise.race([settled, late])
  if (how !== 'idle') {
    const diag = await Promise.race([
      page.evaluate(() => (window as unknown as { diag: () => unknown }).diag()),
      new Promise((resolve) => setTimeout(() => resolve('evaluate did not answer in 5 s'), 5000)),
    ])
    console.log('DIAG', how, Date.now() - t0, JSON.stringify(diag, null, 1))
    const later = await Promise.race([settled, new Promise<string>((r) => setTimeout(() => r('still late'), 10000))])
    console.log('DIAG then', later, Date.now() - t0)
    const diag2 = await Promise.race([
      page.evaluate(() => (window as unknown as { diag: () => unknown }).diag()),
      new Promise((resolve) => setTimeout(() => resolve('evaluate did not answer in 5 s'), 5000)),
    ])
    console.log('DIAG2', JSON.stringify(diag2, null, 1))
    throw new Error('page never idle: ' + how)
  }
  expect(await pageScroll(page)).toEqual({ extra: 0, top: 0 })
}

test.afterEach(async ({ request }) => {
  await request.post('/api/investigations/close')
})

test('the wheel never scrolls the page past the app', async ({ page }) => {
  page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') console.log('PAGE', m.type(), m.text().slice(0, 300)) })
  page.on('pageerror', (e) => console.log('PAGEERROR', e.message))
  page.on('crash', () => console.log('PAGE CRASHED'))
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, unknown>
    const since = performance.now()
    const raf: Record<string, number> = {}
    const ro: Record<string, number> = {}
    let longMs = 0
    let longN = 0
    let frames = 0
    let lastFrame = 0
    const where = () => (new Error().stack ?? '').split('\n').slice(2, 5).map((l) => l.trim().slice(0, 120)).join(' < ')
    const origRaf = window.requestAnimationFrame.bind(window)
    window.requestAnimationFrame = (cb) => {
      const k = where()
      raf[k] = (raf[k] ?? 0) + 1
      return origRaf((t) => { frames += 1; lastFrame = performance.now(); cb(t) })
    }
    const OrigRO = window.ResizeObserver
    window.ResizeObserver = class extends OrigRO {
      constructor(cb: ResizeObserverCallback) {
        const k = where()
        super((entries, obs) => { ro[k] = (ro[k] ?? 0) + 1; cb(entries, obs) })
      }
    }
    try {
      new PerformanceObserver((list) => { for (const e of list.getEntries()) { longMs += e.duration; longN += 1 } }).observe({ type: 'longtask', buffered: true })
    } catch { /* none */ }
    const top = (o: Record<string, number>) => Object.entries(o).sort((a, b) => b[1] - a[1]).slice(0, 6)
    w.diag = () => {
      const out = { t: Math.round(performance.now() - since), frames, sinceLastFrame: Math.round(performance.now() - lastFrame), longN, longMs: Math.round(longMs), raf: top(raf), ro: top(ro), canvases: document.querySelectorAll('canvas').length, extra: document.scrollingElement!.scrollHeight - window.innerHeight, hidden: document.hidden, focus: document.hasFocus() }
      for (const k of Object.keys(raf)) delete raf[k]
      for (const k of Object.keys(ro)) delete ro[k]
      frames = 0; longMs = 0; longN = 0
      return out
    }
  })
  await page.addInitScript(() => {
    const counted = window as unknown as { wheels: number }
    counted.wheels = 0
    window.addEventListener('wheel', () => (counted.wheels += 1), { capture: true, passive: true })
  })
  await openDemo(page)
  const outline = page.getByRole('complementary', { name: 'Outline' })
  const nodes = outline.getByRole('list', { name: 'Nodes' })
  await expect(nodes.getByRole('button', { name: /^A-S2/ })).toBeVisible()
  // The node list is longer than its box here, the case that used to stretch the page.
  expect(await nodes.evaluate((list) => list.scrollHeight > list.clientHeight)).toBe(true)
  expect(await pageScroll(page)).toEqual({ extra: 0, top: 0 })

  await wheelOver(page, outline)
  // The outline took the wheel itself.
  await expect.poll(() => outline.evaluate((aside) => aside.scrollTop)).toBeGreaterThan(0)
  // So does the node list, below the window's edge until the outline scrolled.
  await nodes.scrollIntoViewIfNeeded()
  await wheelOver(page, nodes)
  await expect.poll(() => nodes.evaluate((list) => list.scrollTop)).toBeGreaterThan(0)
  await wheelOver(page, page.locator('header').first())
  await wheelOver(page, page.locator('.react-flow__pane'))

  await nodes.getByRole('button', { name: /^A-S2/ }).click()
  await expect(page.getByRole('heading', { name: 'A-S2' })).toBeVisible()
  await wheelOver(page, page.getByRole('heading', { name: 'A-S2' }))

  for (const view of ['History', 'Analyses']) {
    await page.getByRole('button', { name: view, exact: true }).click()
    await wheelOver(page, page.locator('main').first())
  }
})
