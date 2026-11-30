import { apiAs, createPipeline, expect, signIn, test, uid } from './fixtures'

// A job of a pipeline and a SQL step whose SQL is wrong: the run fails at the SQL, the SQL is put
// right, and the run is retried from that step, which leaves the pipeline out.
test('a failed job run is retried from the step it stopped at, once its SQL is fixed', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id: pipelineId, name: pipelineName } = await createPipeline(api)
  const pipeline = await (await api.get(`pipelines/${pipelineId}`)).json()
  const name = uid('e2e-job')
  const sql = (statement: string) => ({
    kind: 'SQL',
    name: 'check',
    connection_id: pipeline.destination_connection_id,
    statement,
  })
  const created = await api.post('jobs', {
    data: {
      name,
      schedule_type: 'MANUAL',
      steps: [{ kind: 'PIPELINE', pipeline_id: pipelineId }, sql('SELEC 1')],
    },
  })
  expect(created.status(), await created.text()).toBe(201)
  const job = (await created.json()) as { id: string }
  const started = await api.post(`jobs/${job.id}/runs`)
  expect(started.status(), await started.text()).toBe(201)
  const run = (await started.json()) as { id: string }
  await expect
    .poll(async () => (await (await api.get(`job-runs/${run.id}`)).json()).status, { timeout: 90_000 })
    .toBe('FAILED')

  await signIn(page)
  await page.getByRole('link', { name: 'Jobs', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Jobs' })).toBeVisible()
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(name) })).toBeVisible()

  // The flow: the pipeline, then the SQL, each a group of its own.
  const flow = page.getByRole('group', { name: "The job's steps, in the order they run" })
  await expect(flow.getByRole('link', { name: pipelineName, exact: true })).toBeVisible()
  await expect(flow).toContainText('Step 2')
  await expect(flow).toContainText(`SQL on ${pipeline.destination_connection_name}`)

  // Its one run, failed, opens to a page of its own.
  const row = page.getByRole('row').filter({ hasText: 'Failed' })
  await row.getByRole('link').click()
  await expect(page.getByRole('heading', { level: 1, name: /Run of/ })).toBeVisible()
  const steps = page.getByRole('list', { name: 'Steps', exact: true }).getByRole('listitem')
  await expect(steps.nth(0)).toContainText('Succeeded')
  await expect(steps.nth(1)).toContainText('SELEC')
  const retry = page.getByRole('button', { name: 'Retry from failed step' })
  await expect(retry).toBeVisible()

  // The SQL is fixed, as someone would in the job's form, and the run retried.
  const fixed = await api.patch(`jobs/${job.id}`, {
    data: { steps: [{ kind: 'PIPELINE', pipeline_id: pipelineId }, sql('SELECT 1')] },
  })
  expect(fixed.status(), await fixed.text()).toBe(200)
  await retry.click()
  await expect(page.getByRole('link', { name: 'an earlier run' })).toBeVisible()
  const again = page.getByRole('list', { name: 'Steps', exact: true }).getByRole('listitem')
  await expect(again.nth(0)).toContainText('Left out')
  await expect(again.nth(1)).toContainText('Succeeded', { timeout: 90_000 })
  await expect(page.getByText('1 of 2 succeeded')).toBeVisible()
  // Only the SQL ran: the pipeline has the one run the first job run started.
  expect((await (await api.get(`pipelines/${pipelineId}/runs`)).json()).total).toBe(1)
})
