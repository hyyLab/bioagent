import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Backend API base: override with VITE_API_BASE in .env if needed.
// In dev, /api is proxied to the FastAPI server; in production builds the
// same-origin /api paths are served by FastAPI (or your reverse proxy).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.VITE_API_PROXY || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
