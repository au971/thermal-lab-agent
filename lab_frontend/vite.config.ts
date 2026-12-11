import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import pkg from './package.json'
import { resolveEndpoints } from '../shared/endpoints.mjs'
import { UI_STATE } from '../shared/ui_state.mjs'

// Single endpoint source (shared/endpoints.json + config.local.json + LAB_*_URL env).
const endpoints = resolveEndpoints()

export default defineConfig({
  plugins: [vue()],

  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
    __LAB_ENDPOINTS__: JSON.stringify({
      backend_url: endpoints.backend_url,
      agent_url: endpoints.agent_url,
    }),
    // The single agent-settable UI-state definition (shared/ui_state.json).
    __LAB_UI_STATE__: JSON.stringify(UI_STATE),
  },
  server: {
    port: Number(new URL(endpoints.frontend_url).port) || 5173,
  },
  test: {
    environment: 'jsdom',
    globals: true
  }
})
