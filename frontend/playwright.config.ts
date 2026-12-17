import { chmodSync, mkdirSync, mkdtempSync, realpathSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { defineConfig } from '@playwright/test'

// UI checks against the real backend serving the built interface (run `npm run build` first).
// Everything the tests write goes to a fresh temporary folder, including app settings.
// realpath expands Windows short names (RUNNER~1), matching the paths the backend shows.
process.env.E2E_DIR ??= realpathSync.native(mkdtempSync(join(tmpdir(), 'chembook3d-e2e-')))
// E2E_PORT and E2E_SAGA_PORT move both servers, for a second run on the same computer.
const port = Number(process.env.E2E_PORT ?? 8766)
// The fake Saga of the SSH server tests (D122); saga.spec.ts reads the same variable.
const SAGA_PORT = Number((process.env.E2E_SAGA_PORT ??= '8767'))

// D92: the Claude panel runs tests/fake_claude.py instead of Claude Code, through a `claude`
// command as Windows (a .cmd file, as npm installs it) or a shell would find it.
function venvPython(): string {
  const root = resolve(import.meta.dirname, '..')
  return process.platform === 'win32' ? join(root, '.venv', 'Scripts', 'python.exe') : join(root, '.venv', 'bin', 'python')
}

function fakeClaude(): string {
  const root = resolve(import.meta.dirname, '..')
  const windows = process.platform === 'win32'
  const python = venvPython()
  const script = join(root, 'tests', 'fake_claude.py')
  const folder = join(process.env.E2E_DIR!, 'bin')
  mkdirSync(folder, { recursive: true })
  const path = join(folder, windows ? 'claude.cmd' : 'claude')
  writeFileSync(path, windows ? `@"${python}" "${script}" %*\r\n` : `#!/bin/sh\nexec "${python}" "${script}" "$@"\n`)
  if (!windows) chmodSync(path, 0o755)
  return path
}

// D318: a CREST conformer search runs tests/fake_crest.py, a stand-in that writes a small ensemble.
function fakeCrest(): string {
  const root = resolve(import.meta.dirname, '..')
  const windows = process.platform === 'win32'
  const python = venvPython()
  const script = join(root, 'tests', 'fake_crest.py')
  const folder = join(process.env.E2E_DIR!, 'bin')
  mkdirSync(folder, { recursive: true })
  const path = join(folder, windows ? 'crest.cmd' : 'crest')
  writeFileSync(path, windows ? `@"${python}" "${script}" %*\r\n` : `#!/bin/sh\nexec "${python}" "${script}" "$@"\n`)
  if (!windows) chmodSync(path, 0o755)
  return path
}

export default defineConfig({
  testDir: './e2e',
  globalSetup: './e2e/global-setup.ts',
  fullyParallel: false,
  workers: 1, // the backend has one open investigation at a time
  retries: 0,
  // The CI runners (Windows above all) are sometimes slow to create an investigation or parse a
  // large output; a lost wait there leaves a request running into the next test.
  expect: { timeout: process.env.CI ? 15_000 : 5_000 },
  reporter: process.env.CI ? [['list'], ['github'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    viewport: { width: 1600, height: 1000 },
    trace: 'retain-on-failure',
    permissions: ['clipboard-read', 'clipboard-write'],
    launchOptions: process.env.PLAYWRIGHT_CHROMIUM_PATH
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH }
      : {},
  },
  webServer: [
    {
      command: `uv run chembook3d --no-browser --port ${port}`,
      cwd: resolve(import.meta.dirname, '..'),
      url: `http://127.0.0.1:${port}/api/health`,
      reuseExistingServer: false,
      env: {
        CHEMBOOK3D_CONFIG_DIR: join(process.env.E2E_DIR, 'config'),
        CHEMBOOK3D_CLAUDE: fakeClaude(),
        // D93: a cloud job's launch first asks a question, as the folder trust question does.
        FAKE_CLAUDE_CLOUD: 'ask',
        FAKE_CLAUDE_LOG: join(process.env.E2E_DIR, 'fake-claude-cloud.log'),
        // D213: local jobs run the worker's test method with the app's own Python
        CHEMBOOK3D_LOCAL_PYTHON: venvPython(),
        CHEMBOOK3D_LOCAL_STUB: '1',
        // Seconds the stub engine waits per energy; a test that must see its job running asks for
        // more with `stub_delay_s` in the job's start request (local-jobs.spec.ts).
        CHEMBOOK3D_LOCAL_STUB_DELAY: '0.15',
        CHEMBOOK3D_TOOLS_DIR: join(process.env.E2E_DIR, 'tools'),
        CHEMBOOK3D_CREST: fakeCrest(),
        // D235g: Discard moves playgrounds here, not to this computer's recycle bin
        CHEMBOOK3D_TRASH_DIR: join(process.env.E2E_DIR, 'trash'),
      },
    },
    // D122: a stand-in for Saga (tests/fake_ssh_server.py): password, then a one-time code.
    {
      command: `uv run python -m tests.fake_ssh_server --port ${SAGA_PORT} --root "${join(process.env.E2E_DIR, 'saga')}"`,
      cwd: resolve(import.meta.dirname, '..'),
      port: SAGA_PORT,
      reuseExistingServer: false,
    },
  ],
})
