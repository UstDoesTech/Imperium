import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `vite build`                    -> ../app_static  (served by the Databricks App)
// `vite build --mode demo`        -> ../demo_static (Python engine in the browser; Pyodide from its CDN)
// `vite build --mode demo-local`  -> ../demo_static (same, with Pyodide self-hosted from public-demo/)
export default defineConfig(({ mode }) => {
  const demo = mode.startsWith('demo')
  return {
  base: './',
  plugins: [react()],
  publicDir: mode === 'demo-local' ? 'public-demo' : false,
  define: { __DEMO__: JSON.stringify(demo) },
  build: {
    outDir: demo ? '../demo_static' : '../app_static',
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
  },
  server: {
    fs: { allow: ['..'] },
    proxy: { '/api': 'http://localhost:8000' },
  },
  }
})
