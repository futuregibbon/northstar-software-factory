import { readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig(({ command, isPreview }) => {
  if (command !== 'serve' || isPreview) return { plugins: [react()] }
  const { NORTHSTAR_DEV_CERT, NORTHSTAR_DEV_KEY, NORTHSTAR_DEV_API_PORT = '8000' } = process.env
  const port = Number(NORTHSTAR_DEV_API_PORT)
  if (!NORTHSTAR_DEV_CERT || !NORTHSTAR_DEV_KEY || !Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('Set NORTHSTAR_DEV_CERT, NORTHSTAR_DEV_KEY and a valid loopback API port for HTTPS development')
  }
  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      strictPort: true,
      https: { cert: readFileSync(NORTHSTAR_DEV_CERT), key: readFileSync(NORTHSTAR_DEV_KEY) },
      proxy: {
        '^/api/': {
          target: `http://127.0.0.1:${port}`,
          rewrite: (path) => path.replace(/^\/api/, ''),
        },
      },
    },
  }
})
