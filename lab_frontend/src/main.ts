import { createApp } from 'vue'
import App from './App.vue'
import axios from 'axios'

import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'

import 'element-plus/theme-chalk/dark/css-vars.css'

import { BACKEND_URL } from './api/endpoints'

let authToken = ''
try {
  const res = await fetch(`${BACKEND_URL}/api/ui/auth-token`, { signal: AbortSignal.timeout(3000) })
  const data = await res.json()
  authToken = data.token || ''
} catch (e) {
  authToken = ''
}
window.__LAB_OS_TOKEN__ = authToken

axios.interceptors.request.use(config => {
  if (authToken) config.headers['X-Auth-Token'] = authToken
  config.headers['X-Lab-Client'] = 'web'
  return config
})

const origFetch = window.fetch.bind(window)
window.fetch = (input, init = {}) => {
  if (authToken) {
    init.headers = { ...(init.headers || {}), 'X-Auth-Token': authToken, 'X-Lab-Client': 'web' }
  }
  return origFetch(input, init)
}

const app = createApp(App)

app.use(ElementPlus)
app.mount('#app')
