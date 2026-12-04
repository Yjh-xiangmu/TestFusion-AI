import { fileURLToPath } from 'node:url'
import type { UserConfig } from 'vite'

export function localServer(port: number): UserConfig {
  const proxy = {
    '^/api(?:/|$)': {
      target: process.env.TESTFUSION_API_TARGET || 'http://127.0.0.1:8000',
      timeout: 340_000,
      proxyTimeout: 340_000,
    },
  }
  const listener = { host: '127.0.0.1', port, strictPort: true, proxy }
  const frontendRoot = fileURLToPath(new URL('.', import.meta.url))
  const allowedRoots = port === 5174
    ? [frontendRoot, fileURLToPath(new URL('../admin-frontend', import.meta.url))]
    : [frontendRoot]
  return {
    resolve: { dedupe: ['vue', 'vue-router', 'element-plus', '@lucide/vue'] },
    server: {
      ...listener,
      fs: { allow: allowedRoots },
    },
    preview: listener,
  }
}
