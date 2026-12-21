import { defineConfig, devices } from '@playwright/test'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'

const backend = resolve(import.meta.dirname, '../backend')
const dataDir = resolve(tmpdir(), `ai-data-detective-e2e-${process.pid}`)

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['line'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: 'http://127.0.0.1:15173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    ...devices['Desktop Chrome'],
    channel: 'chrome',
  },
  webServer: [
    {
      command: '.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 18100',
      cwd: backend,
      url: 'http://127.0.0.1:18100/api/v1/health',
      timeout: 120_000,
      reuseExistingServer: false,
      env: {
        ...process.env,
        ADD_DATA_DIR: dataDir,
        ADD_ENV_FILE: '/dev/null',
        ADD_AUTH_MODE: 'none',
        ADD_LLM_PROVIDER: 'none',
        ADD_SANDBOX_MODE: 'local',
        ADD_CORS_ORIGINS: 'http://127.0.0.1:15173',
      },
    },
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 15173 --strictPort',
      cwd: import.meta.dirname,
      url: 'http://127.0.0.1:15173',
      timeout: 120_000,
      reuseExistingServer: false,
      env: { ...process.env, VITE_API_TARGET: 'http://127.0.0.1:18100' },
    },
  ],
})
