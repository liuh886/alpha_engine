/// <reference types="vitest" />
import { defineConfig } from 'vitest/config'
import path from 'path'
import { fileURLToPath } from 'url'

export default defineConfig({
  resolve: {
    alias: {
      '@': path.resolve(fileURLToPath(new URL('.', import.meta.url)), './src'),
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: [fileURLToPath(new URL('./src/test/setup.ts', import.meta.url)).replace(/\\/g, '/')],
    css: true,
    exclude: ['e2e/**', 'node_modules/**'],
    // Complex DOM and Radix UI renders under jsdom can exceed 5s on loaded
    // developer machines even though the assertions themselves are instant.
    testTimeout: 20000,
    maxWorkers: 4,
  },
})
