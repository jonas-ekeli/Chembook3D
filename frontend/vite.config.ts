import type { ClientRequest, IncomingMessage } from 'node:http'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// During `npm run dev`, API calls go to the Python backend (`uv run chembook3d --no-browser`).
const BACKEND = 'http://127.0.0.1:8765'
const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]'])

// D312c: the backend takes only its own address as a page's Origin, so the dev page's origin
// (this server's port) is passed on as the backend's. Any other origin, such as another web
// page's, is passed on as it is (and refused there); a request without one keeps none.
function asBackend(request: ClientRequest, incoming: IncomingMessage) {
  const origin = incoming.headers.origin
  if (!origin) return
  try {
    const url = new URL(origin)
    const port = Number(url.port || 80)
    if (url.protocol === 'http:' && LOOPBACK.has(url.hostname) && port === incoming.socket.localPort) {
      request.setHeader('origin', BACKEND)
    }
  } catch {
    // not a URL: left as it is
  }
}

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': {
        target: BACKEND,
        ws: true, // the Claude panel's terminal is a WebSocket (D92)
        configure: (proxy) => {
          proxy.on('proxyReq', asBackend)
          proxy.on('proxyReqWs', asBackend)
        },
      },
    },
  },
  build: {
    // The licences of the bundled packages, served beside the app (THIRD-PARTY-NOTICES.md).
    license: { fileName: 'third-party-licenses.md' },
    // The chunks over 1 MB are Ketcher (7.6 MB with its parts), ELK and the app itself; the
    // libraries load on demand and the app is served locally, so their size costs little.
    chunkSizeWarningLimit: 8000,
    rolldownOptions: {
      onLog(level, log, handler) {
        // 3Dmol.js uses eval internally; that is its own code, not ours.
        if (log.code === 'EVAL' && log.id?.includes('3dmol')) return
        handler(level, log)
      },
    },
  },
})
