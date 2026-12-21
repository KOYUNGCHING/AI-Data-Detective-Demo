import { expect, test, type APIRequestContext } from '@playwright/test'

const API = '/api/v1'

function headers(workspace: string) {
  return { 'X-Workspace-ID': workspace, 'X-Requested-With': 'add-e2e' }
}

async function post<T>(request: APIRequestContext, path: string, workspace: string, body?: unknown): Promise<T> {
  const response = await request.post(`${API}${path}`, { headers: headers(workspace), data: body })
  expect(response.ok(), `POST ${path}: ${await response.text()}`).toBeTruthy()
  return (await response.json()).data as T
}

async function upload(request: APIRequestContext, workspace: string, name: string, csv: string) {
  const response = await request.post(`${API}/datasets`, {
    headers: headers(workspace),
    multipart: { file: { name, mimeType: 'text/csv', buffer: Buffer.from(csv) } },
  })
  expect(response.ok(), `upload ${name}: ${await response.text()}`).toBeTruthy()
  return (await response.json()).data as { dataset: { id: string; name: string }; version: { id: string } }
}

test('Workflow 頁可重跑 Python 清理並顯示逐步 lineage', async ({ page, request }) => {
  const workspace = await post<{ id: string }>(request, '/workspaces', 'ws_default', { name: 'E2E Workflow' })
  const source = await upload(request, workspace.id, 'workflow-source.csv', 'x,group\n1,a\n2,a\n2,a\n3,b\n')
  const target = await upload(request, workspace.id, 'workflow-target.csv', 'x,group\n10,a\n11,a\n11,a\n12,b\n')
  const python = await post<{ run_id: string }>(request, '/python/execute', workspace.id, {
    dataset_id: source.dataset.id,
    code: "clean = df.drop_duplicates()\nsave_dataframe(clean, 'deduplicated')",
  })
  await post(request, `/python/runs/${python.run_id}/publish`, workspace.id, { index: 0, confirm: true })
  const workflow = await post<{ id: string }>(request, '/workflows', workspace.id, {
    dataset_id: source.dataset.id, name: 'Python 完整重跑 E2E', include: ['cleaning'],
  })

  await page.addInitScript(({ ws, ds, vid }) => {
    localStorage.setItem('add.workspace', ws)
    localStorage.setItem('add.mode', 'professional')
    localStorage.setItem('add.selection', JSON.stringify({ datasetId: ds, versionId: vid }))
  }, { ws: workspace.id, ds: target.dataset.id, vid: target.version.id })

  await page.goto('/workflows')
  await expect(page.getByRole('heading', { name: 'Python 完整重跑 E2E' })).toBeVisible()
  await expect(page.getByText('Python 清理', { exact: true })).toBeVisible()
  await page.getByLabel('目標資料集').selectOption(target.dataset.id)
  await page.getByRole('button', { name: '比對欄位' }).click()
  await expect(page.getByText('欄位比對通過，可以預覽並執行。')).toBeVisible()
  await page.getByLabel(/我確認要在目標資料集建立新版本/).check()
  await page.getByRole('button', { name: '執行', exact: true }).click()

  const record = page.getByRole('heading', { name: '執行紀錄' }).locator('..')
  await expect(record.getByText('completed', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(record.getByText(/輸入 dv_.* → 輸出 dv_/)).toBeVisible()
  await record.getByText('參數與產物 lineage').click()
  await expect(record.getByText(/python_run/)).toBeVisible()

  const run = await request.get(`${API}/workflows/${workflow.id}`, { headers: headers(workspace.id) })
  const body = (await run.json()).data as { runs: { results: Array<Record<string, unknown>> }[] }
  expect(body.runs[0].results[0]).toMatchObject({ kind: 'python', status: 'completed' })
  expect(body.runs[0].results[0].input_version_id).toBeTruthy()
  expect(body.runs[0].results[0].output_version_id).toBeTruthy()
})
