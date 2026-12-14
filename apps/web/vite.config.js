import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { readFileSync } from 'node:fs'

const tlsCert = process.env.STAGE2A_TLS_CERT_FILE
const tlsKey = process.env.STAGE2A_TLS_KEY_FILE
const apiTarget = process.env.STAGE2A_API_PROXY_TARGET

export default defineConfig({
  plugins: [vue()],
  test: { environment: 'jsdom' },
  server: {
    ...(tlsCert && tlsKey ? { https: { cert: readFileSync(tlsCert), key: readFileSync(tlsKey) } } : {}),
    ...(apiTarget ? { proxy: { '/api': { target: apiTarget, changeOrigin: true } } } : {}),
  },
})
