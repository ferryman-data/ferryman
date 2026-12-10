import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import AuditLog from './AuditLog'
import { api, type AuditEvent } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import * as csv from '../lib/csv'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})

const event = (over: Partial<AuditEvent> = {}): AuditEvent => ({
  id: 'e1',
  actor_kind: 'user',
  actor_name: 'admin@x.dev',
  action: 'pipeline.delete',
  target_type: 'pipeline',
  target_id: 'p1',
  target_name: 'orders-copy',
  detail: null,
  created_at: '2026-10-18T10:00:00Z',
  ...over,
})

async function chooseArea(text: string) {
  fireEvent.click(screen.getByLabelText('Filter by area'))
  await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
  const opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) => o.textContent === text)
  fireEvent.click(opt as HTMLElement)
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <AuditLog />
    </MemoryRouter>,
  )

describe('Audit log', () => {
  it('is titled and says who did what to what', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [event()], total: 1 })
    renderPage()

    expect(screen.getByRole('heading', { level: 1, name: 'Audit log' })).toBeInTheDocument()
    const row = (await screen.findByText('orders-copy')).closest('tr')!
    expect(within(row).getByText('admin@x.dev')).toBeInTheDocument()
    expect(within(row).getByText('Deleted pipeline')).toBeInTheDocument()
  })

  it('opens a row to show the exact time, the full target id and the whole detail', async () => {
    const id = '0b6f3c4e-9a1d-4e7b-8c2f-5d3a1b7e9f40'
    const runId = '7d1e2f3a-4b5c-4d6e-8f9a-0b1c2d3e4f5a'
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [event({ target_name: null, target_id: id, detail: { run_id: runId } })],
      total: 1,
    })
    renderPage()
    const toggle = await screen.findByRole('button', { expanded: false })
    const row = toggle.closest('tr')!
    expect(row.querySelectorAll('[title]')).toHaveLength(0)
    expect(row).not.toHaveTextContent(id)

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const panel = document.getElementById(toggle.getAttribute('aria-controls')!)!
    expect(panel).toHaveTextContent(id)
    expect(panel).toHaveTextContent(runId)
    expect(panel).toHaveTextContent(/2026/)

    fireEvent.click(toggle)
    expect(document.getElementById(toggle.getAttribute('aria-controls')!)).toBeNull()
  })

  it('says when an API key, not a person, did it', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [event({ actor_kind: 'api_key', actor_name: 'ci-deploy', action: 'run.trigger' })],
      total: 1,
    })
    renderPage()
    const row = (await screen.findByText('Started run')).closest('tr')!
    expect(within(row).getByText('API key ci-deploy')).toBeInTheDocument()
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [event()], total: 1 })
    renderPage()
    await screen.findByText('orders-copy')
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('leaves an empty Details cell out of the phone card, with no label over nothing', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [
        event({
          id: 'e1',
          action: 'auth.login',
          target_type: 'user',
          target_name: 'admin@x.dev',
          detail: null,
        }),
        event({
          id: 'e2',
          action: 'connection.update',
          target_name: 'warehouse',
          detail: { fields: ['config'] },
        }),
      ],
      total: 2,
    })
    renderPage()
    await screen.findByText('Changed settings')
    const details = [...document.querySelectorAll('tbody tr')].map((tr) => tr.lastElementChild as HTMLElement)
    expect(details[0]).toHaveClass('card-hide')
    expect(details[0].dataset.label).toBeUndefined()
    expect(details[1]).not.toHaveClass('card-hide')
    expect(details[1].dataset.label).toBe('Details')
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('shows what an update changed, never a value', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [
        event({ action: 'connection.update', target_name: 'warehouse', detail: { fields: ['config'] } }),
      ],
      total: 1,
    })
    renderPage()
    expect(await screen.findByText('Changed settings')).toBeInTheDocument()
  })

  it('shows a loading state, then an empty one', async () => {
    let resolve!: (v: { items: AuditEvent[]; total: number }) => void
    vi.spyOn(api, 'listAudit').mockReturnValue(new Promise((r) => (resolve = r)))
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    resolve({ items: [], total: 0 })
    expect(await screen.findByText('No events yet')).toBeInTheDocument()
  })

  it('reports a failed load and not an empty log', async () => {
    vi.spyOn(api, 'listAudit').mockRejectedValue(new Error('boom'))
    renderPage()
    expect(await screen.findByText(/Could not load the audit log/)).toBeInTheDocument()
    expect(screen.queryByText('No events yet')).toBeNull()
  })

  it('asks for the first page, newest first as the API returns it', async () => {
    const list = vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [], total: 0 })
    renderPage()
    await waitFor(() => expect(list).toHaveBeenCalled())
    expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, action: undefined })
  })

  it('filters by area and goes back to the first page', async () => {
    const list = vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [event()], total: 30 })
    renderPage()
    await screen.findByText('orders-copy')

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 15, action: undefined }))

    await chooseArea('Pipelines')

    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, action: 'pipeline.' }))
  })

  it('keeps the rows on screen, marked as being read again, while another filter is answered', async () => {
    let answer: (page: { items: AuditEvent[]; total: number }) => void = () => {}
    vi.spyOn(api, 'listAudit')
      .mockResolvedValueOnce({ items: [event()], total: 1 })
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    renderPage()
    await screen.findByText('orders-copy')
    const table = screen.getByRole('table')
    expect(table).not.toHaveAttribute('aria-busy')

    await chooseArea('Pipelines')
    await waitFor(() => expect(table).toHaveAttribute('aria-busy', 'true'))
    expect(screen.getByText('orders-copy')).toBeInTheDocument()
    expect(screen.getByText('Updating…')).toBeInTheDocument()

    answer({ items: [event({ id: 'e2', target_name: 'customers-copy' })], total: 1 })
    await screen.findByText('customers-copy')
    expect(table).not.toHaveAttribute('aria-busy')
    expect(screen.queryByText('Updating…')).not.toBeInTheDocument()
  })

  it("filters by the target's name, and names a run by its pipeline, linked to it", async () => {
    // An id means nothing on screen and could not be searched: "what happened to orders" can.
    const run = event({
      id: 'e2',
      action: 'run.trigger',
      target_type: 'run',
      target_id: 'b7cdff3c-adde-4d8a-92ab-0123456789ab',
      target_name: 'orders',
      detail: { pipeline_id: 'p7' },
      target_exists: true,
    })
    const list = vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [run], total: 1 })
    render(
      <MemoryRouter initialEntries={['/audit?target=ord']}>
        <AuditLog />
      </MemoryRouter>,
    )
    expect(await screen.findByRole('link', { name: 'orders' })).toHaveAttribute('href', '/pipelines/p7')
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ target: 'ord' }))
    expect(screen.queryByText(/b7cdff3c/)).not.toBeInTheDocument()

    fireEvent.change(screen.getByRole('searchbox', { name: 'Filter by target name' }), {
      target: { value: 'customers' },
    })
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ target: 'customers' })),
    )
  })

  it('filters by who acted and by a range of days, sent as the instants those days start and end', async () => {
    // #290: "what did this person change last week" could not be asked.
    const list = vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [event()], total: 1 })
    render(
      <MemoryRouter initialEntries={['/audit?who=robot&from=2026-10-12&to=2026-10-18']}>
        <AuditLog />
      </MemoryRouter>,
    )
    await screen.findByText('orders-copy')
    expect(list).toHaveBeenLastCalledWith({
      limit: 15,
      offset: 0,
      action: undefined,
      who: 'robot',
      target: undefined,
      since: new Date(2026, 9, 12).toISOString(),
      // The last day is included: the range ends where the next one starts.
      until: new Date(2026, 9, 19).toISOString(),
    })
    expect(screen.getByRole('searchbox', { name: 'Filter by who made the change' })).toHaveValue('robot')
    expect(screen.getByLabelText('From this day')).toHaveValue('2026-10-12')

    fireEvent.change(screen.getByLabelText('To this day'), { target: { value: '' } })
    await waitFor(() => expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ until: undefined })))
  })

  it('links a target that still has a page, and names a deleted one as text', async () => {
    // #290: targets were text; a link to a deleted pipeline would open "not found".
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [
        event({ id: 'a', target_id: 'p1', target_name: 'kept', target_exists: true }),
        event({ id: 'b', target_id: 'p2', target_name: 'gone', target_exists: false }),
        event({
          id: 'c',
          target_type: 'user',
          target_id: 'u9',
          target_name: 'ann@x.dev',
          target_exists: null,
        }),
      ],
      total: 3,
    })
    renderPage()
    expect(await screen.findByRole('link', { name: 'kept' })).toHaveAttribute('href', '/pipelines/p1')
    expect(screen.queryByRole('link', { name: 'gone' })).toBeNull()
    expect(screen.getByText('gone')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'ann@x.dev' })).toBeNull()
  })

  it('names a connection the viewer may not use without linking it, and keeps its row', async () => {
    // Review of #364: permission to edit connections is not access to a restricted one.
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [
        event({
          id: 'a',
          target_type: 'connection',
          target_id: 'c1',
          target_name: 'open',
          target_exists: true,
          target_usable: true,
        }),
        event({
          id: 'b',
          target_type: 'connection',
          target_id: 'c2',
          target_name: 'locked',
          target_exists: true,
          target_usable: false,
        }),
      ],
      total: 2,
    })
    renderPage()
    expect(await screen.findByRole('link', { name: 'open' })).toHaveAttribute('href', '/connections/c1/edit')
    expect(screen.getByText('locked')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'locked' })).toBeNull()
  })

  it('gives no link to a page the viewer may not open', async () => {
    signInAs(['audit:view'])
    vi.spyOn(api, 'listAudit').mockResolvedValue({
      items: [event({ target_exists: true })],
      total: 1,
    })
    renderPage()
    await screen.findByText('orders-copy')
    expect(screen.queryByRole('link', { name: 'orders-copy' })).toBeNull()
  })

  it('downloads every event the filters match as CSV, a page at a time, and says how many', async () => {
    // #290: there was no export for an auditor.
    const first = Array.from({ length: 200 }, (_, i) => event({ id: `e${i}`, target_name: `t${i}` }))
    const list = vi.spyOn(api, 'listAudit').mockImplementation(async (params) =>
      params?.limit === 200
        ? {
            items: params.offset === 0 ? first : [event({ id: 'last', target_name: '=cmd()' })],
            total: 201,
          }
        : { items: [event()], total: 201 },
    )
    const saved = vi.spyOn(csv, 'saveText').mockImplementation(() => {})
    render(
      <MemoryRouter initialEntries={['/audit?area=pipeline.']}>
        <AuditLog />
      </MemoryRouter>,
    )
    await screen.findByText('orders-copy')
    fireEvent.click(screen.getByRole('button', { name: 'Download CSV' }))

    await waitFor(() => expect(saved).toHaveBeenCalledTimes(1))
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ action: 'pipeline.', limit: 200, offset: 0 }))
    // Review of #364: the range ends just after the first page's newest event for every later
    // page, so an event recorded meanwhile can't push the rest down and save a row twice.
    expect(list).toHaveBeenCalledWith({
      action: 'pipeline.',
      who: undefined,
      target: undefined,
      since: undefined,
      until: '2026-10-18T10:00:00.000001Z',
      limit: 200,
      offset: 200,
    })
    const [name, text] = saved.mock.calls[0]
    expect(name).toBe('ferryman-audit-log.csv')
    expect(text.split('\r\n')).toHaveLength(203)
    expect(text).toContain('"When (UTC)","Who","Kind","Action","Target type","Target","Target id","Details"')
    // A name a spreadsheet would run is led by an apostrophe.
    expect(text).toContain(`"'=cmd()"`)
    expect(screen.getByRole('status')).toHaveTextContent('Downloaded 201 events.')
  })

  it('says so when the download fails, and saves nothing', async () => {
    vi.spyOn(api, 'listAudit').mockImplementation(async (params) => {
      if (params?.limit === 200) throw new Error('boom')
      return { items: [event()], total: 1 }
    })
    const saved = vi.spyOn(csv, 'saveText').mockImplementation(() => {})
    renderPage()
    await screen.findByText('orders-copy')
    fireEvent.click(screen.getByRole('button', { name: 'Download CSV' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/boom/))
    expect(saved).not.toHaveBeenCalled()
  })

  it('says a filter matched nothing and offers to clear it', async () => {
    vi.spyOn(api, 'listAudit').mockResolvedValue({ items: [], total: 0 })
    renderPage()
    await screen.findByText('No events yet')

    await chooseArea('Runs')

    expect(await screen.findByText(/No events match these filters/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(await screen.findByText('No events yet')).toBeInTheDocument()
  })
})
