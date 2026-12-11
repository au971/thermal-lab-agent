/// <reference types="vite/client" />

export {}

declare global {
  /** Injected by vite.config.js `define` from package.json. */
  const __APP_VERSION__: string
  interface Window {
    __LAB_OS_TOKEN__?: string
  }
}
