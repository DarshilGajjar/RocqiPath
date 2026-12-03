import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
// base './' so the built page loads its files by relative path wherever it is hosted.
export default defineConfig({ base: './', plugins: [react()], build: { target: 'es2022' } })
