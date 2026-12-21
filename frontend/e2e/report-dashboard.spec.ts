import { expect, test, type APIRequestContext } from '@playwright/test'

const API = '/api/v1'

async function data<T>(request: APIRequestContext, method: 'get' | 'post' | 'patch', path: string, workspace = 'ws_default', body?: unknown): Promise<T> {
  const headers = { 'X-Workspace-ID': workspace, 'X-Requested-With': 'add-e2e' }
  const response = method === 'get'
    ? await request.get(`${API}${path}`, { headers })
    : method === 'patch' ? await request.patch(`${API}${path}`, { headers, data: body })
      : await request.post(`${API}${path}`, { headers, data: body })
  expect(response.ok(), `${method.toUpperCase()} ${path}: ${await response.text()}`).toBeTruthy()
  return (await response.json()).data as T
}

test('Dashboard 可一鍵加入範本報告並出現在預覽', async ({ page, request }) => {
  const workspace = await data<{ id: string }>(request, 'post', '/workspaces', 'ws_default', { name: 'E2E 報告驗收' })
  const caseItem = await data<{ id: string; dataset_id: string; active_version_id: string }>(
    request, 'post', '/cases/from-template/sales_trend', workspace.id,
  )
  await data(request, 'patch', `/cases/${caseItem.id}`, workspace.id, { conclusion: '營收趨勢需要持續追蹤，並定期檢視資料品質。' })
  await data(request, 'post', `/cases/${caseItem.id}/evidence`, workspace.id, { source_type: 'profile', source_id: caseItem.active_version_id })
  const eda = await data<{ charts: { id: string }[] }>(request, 'post', '/eda/runs', workspace.id, {
    dataset_id: caseItem.dataset_id, max_charts: 2,
  })
  await data(request, 'post', `/cases/${caseItem.id}/evidence`, workspace.id, { source_type: 'chart', source_id: eda.charts[0].id })
  let dashboard = await data<{ id: string; revision: number }>(request, 'post', '/dashboards', workspace.id, {
    title: '營收決策儀表板', case_id: caseItem.id, description: '提供管理摘要使用',
  })
  dashboard = await data<{ id: string; revision: number }>(request, 'post', `/dashboards/${dashboard.id}/widgets`, workspace.id, {
    revision: dashboard.revision, type: 'text', title: '本期結論', config: { markdown: '**重點**：營收趨勢需要持續追蹤。' },
  })

  await page.addInitScript(({ ws, cid, ds, vid }) => {
    localStorage.setItem('add.workspace', ws)
    localStorage.setItem('add.case', cid)
    localStorage.setItem('add.mode', 'professional')
    localStorage.setItem('add.selection', JSON.stringify({ datasetId: ds, versionId: vid }))
  }, { ws: workspace.id, cid: caseItem.id, ds: caseItem.dataset_id, vid: caseItem.active_version_id })

  await page.goto(`/dashboard?id=${dashboard.id}`)
  await expect(page.getByRole('combobox', { name: '選擇 Dashboard' })).toHaveValue(dashboard.id)
  await expect(page.getByText('本期結論', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '加入報告' }).click()

  await expect(page).toHaveURL(new RegExp(`/reports\\?dashboard=${dashboard.id}`))
  await expect(page.getByRole('region', { name: '建立報告' })).toBeVisible()
  await page.getByText('管理摘要', { exact: true }).click()
  const selectedDashboard = page.getByLabel('一併加入同案件的 Dashboard').getByLabel('營收決策儀表板')
  await expect(selectedDashboard).toBeChecked()
  await page.getByRole('button', { name: '建立報告' }).click()

  await expect(page.getByText(/修訂 r1/)).toBeVisible()
  const preview = page.frameLocator('iframe[title="報告預覽"]')
  await expect(preview.getByRole('heading', { name: /營收決策儀表板/ })).toBeVisible()
  await expect(preview.getByText('重點：營收趨勢需要持續追蹤。', { exact: true })).toBeVisible()
  await expect(preview.getByText(/即時元件於本次報告產生時重新計算/)).toBeVisible()

  const reports = await data<Array<{ template_id: string; sections: Array<{ key: string; dashboard_ids: string[] }> }>>(
    request, 'get', `/reports?case_id=${caseItem.id}`, workspace.id,
  )
  expect(reports[0].template_id).toBe('executive')
  expect(reports[0].sections.find(section => section.key === 'dashboards')?.dashboard_ids).toEqual([dashboard.id])

  await page.getByRole('button', { name: '正式發布 PDF 並鎖定' }).click()
  await expect(page.getByText(/已正式發布並鎖定/)).toBeVisible({ timeout: 45_000 })
  await expect(page.getByRole('link', { name: '下載正式 PDF' })).toBeVisible()
  const deliveries = await data<Array<{ revision: number; pdf_artifact: { size: number } }>>(
    request, 'get', `/reports/${reports[0].id}/revisions`, workspace.id,
  )
  expect(deliveries[0].pdf_artifact.size).toBeGreaterThan(1_000)
  const pdf = await request.get(`${API}/reports/${reports[0].id}/revisions/${deliveries[0].revision}/pdf`, {
    headers: { 'X-Workspace-ID': workspace.id },
  })
  expect(pdf.ok()).toBeTruthy()
  expect((await pdf.body()).subarray(0, 4).toString()).toBe('%PDF')
})
