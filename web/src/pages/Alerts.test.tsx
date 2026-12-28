import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Alerts from './Alerts'
import { api, ApiError, type AlertChannel, type AlertDelivery } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const channel = (over: Partial<AlertChannel> = {}): AlertChannel => ({
  id: 'c1',
  name: 'data-oncall',
  url_host: 'hooks.slack.com',
  format: 'slack',
  enabled: true,
  created_at: '2026-10-24T10:00:00Z',
  ...over,
})

const delivery = (over: Partial<AlertDelivery> = {}): AlertDelivery => ({
  id: 'd1',
  channel_id: 'c1',
  channel_name: 'data-oncall',
  pipeline_id: 'p1',
  pipeline_name: 'orders',
  pipeline_exists: true,
  event: 'run_failed',
  text: 'Ferryman: orders failed after 4 attempts: RuntimeError: boom',
  status: 'sent',
  attempts: 1,
  last_error: null,
  created_at: '2026-10-24T11:00:00Z',
  sent_at: '2026-10-24T11:00:01Z',
  ...over,
})

function stub(channels: AlertChannel[] = [channel()], deliveries: AlertDelivery[] = [delivery()]) {
  vi.spyOn(api, 'listAlertChannels').mockResolvedValue(channels)
  vi.spyOn(api, 'listAlertDeliveries').mockResolvedValue({ items: deliveries, total: deliveries.length })
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Alerts />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Alerts', () => {
  it('lists the channels by name and host, never the URL', async () => {
    signInAs('ADMIN')
    stub()
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'Alerts' })).toBeInTheDocument()
    const row = (await screen.findByText('data-oncall', { selector: 'td.grow' })).closest('tr')!
    expect(within(row).getByText('hooks.slack.com')).toBeInTheDocument()
    expect(within(row).getByText('Slack')).toBeInTheDocument()
  })

  it('lists what was sent, with the pipeline linked and why a send failed', async () => {
    signInAs('ADMIN')
    stub(
      [channel()],
      [
        delivery(),
        delivery({
          id: 'd2',
          event: 'recovered',
          status: 'failed',
          last_error: 'The webhook answered HTTP 404',
        }),
      ],
    )
    renderPage()
    const failed = (await screen.findByText('Recovered')).closest('tr')!
    expect(within(failed).getByText('Not delivered')).toBeInTheDocument()
    expect(within(failed).getByText(/HTTP 404/)).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'orders' })[0]).toHaveAttribute('href', '/pipelines/p1')
  })

  it('names the pipeline without a link to someone who may not see pipelines', async () => {
    signInAs(['alerts:view'])
    stub([channel()], [delivery()])
    renderPage()
    expect(await screen.findByText('orders')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'orders' })).toBeNull()
  })

  it('words a key expiry alert, which has no pipeline', async () => {
    signInAs('ADMIN')
    stub(
      [channel()],
      [
        delivery({
          event: 'api_key_expiring',
          pipeline_id: null,
          pipeline_name: null,
          text: 'Ferryman: API key ci-deploy expires in 14 days (2026-11-07). Create a new key and revoke this one.',
        }),
      ],
    )
    renderPage()
    const row = (await screen.findByText('API key expiring')).closest('tr')!
    expect(within(row).getByText('—')).toBeInTheDocument()
  })

  it('shows whether each channel is on, in a status column', async () => {
    // #143: a turned-off channel was a muted " · off" after its name.
    signInAs('ADMIN')
    stub([channel(), channel({ id: 'c2', name: 'quiet', enabled: false })])
    renderPage()
    const row = (name: string) => screen.getByText(name, { selector: 'td.grow' }).closest('tr')!
    await screen.findByText('quiet', { selector: 'td.grow' })
    expect(within(row('data-oncall')).getByText('On')).toHaveClass('pill', 'ok')
    expect(within(row('quiet')).getByText('Off')).toHaveClass('pill', 'canceled')
  })

  it('acts on a channel through named icon buttons, and says why a test is off', async () => {
    // #141: these were text buttons, and the disabled "Send test" gave no reason.
    signInAs('ADMIN')
    stub([channel(), channel({ id: 'c2', name: 'quiet', enabled: false })])
    renderPage()
    const test = await screen.findByRole('button', { name: 'Send a test alert to data-oncall' })
    expect(test).toHaveClass('btn-icon', 'act-test')
    expect(test).toHaveAccessibleDescription('Send a test alert')
    const off = screen.getByRole('button', { name: 'Send a test alert to quiet' })
    expect(off).toHaveAttribute('aria-disabled', 'true')
    expect(off).toHaveAccessibleDescription('Turn the channel on to send a test')
    expect(screen.getByRole('button', { name: 'Turn on quiet' })).toHaveClass('act-enable')
    expect(screen.getByRole('button', { name: 'Change the webhook URL of quiet' })).toHaveClass('act-edit')
  })

  it("names a deleted pipeline's alert without linking to its page", async () => {
    // #141: the link was drawn whenever pipeline_id was set, and opened "Couldn't load this pipeline".
    signInAs('ADMIN')
    stub(
      [channel()],
      [delivery(), delivery({ id: 'd2', pipeline_id: 'p9', pipeline_name: 'old', pipeline_exists: false })],
    )
    renderPage()
    expect(await screen.findByRole('link', { name: 'orders' })).toHaveClass('link')
    expect(screen.getByText('old')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'old' })).toBeNull()
  })

  it('heads the sent alerts as a section, reachable by heading navigation', async () => {
    // #142: page sections were div.label, so heading navigation skipped them.
    signInAs('ADMIN')
    stub()
    renderPage()
    expect(await screen.findByRole('heading', { level: 2, name: 'Sent alerts' })).toHaveClass('card-title')
  })

  it('shows a delivery waiting to be sent without the in-flight pulse', async () => {
    signInAs('ADMIN')
    stub([channel()], [delivery({ status: 'pending', sent_at: null })])
    renderPage()
    expect(await screen.findByText('Pending')).toHaveClass('pill', 'waiting')
    expect(screen.getByText('Pending')).not.toHaveClass('running')
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    signInAs('ADMIN')
    stub()
    renderPage()
    await screen.findByText('Failed')
    for (const table of document.querySelectorAll<HTMLTableElement>('table.grid')) expectCardLabels(table)
  })

  it('adds a channel with its URL and format', async () => {
    signInAs('ADMIN')
    stub([])
    const create = vi.spyOn(api, 'createAlertChannel').mockResolvedValue(channel())
    renderPage()
    await screen.findByText('No alert channels')
    fireEvent.click(screen.getByRole('button', { name: 'New channel' }))
    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: ' data-oncall ' } })
    fireEvent.change(screen.getByLabelText('Webhook URL *'), {
      target: { value: 'https://hooks.slack.com/x' },
    })
    fireEvent.click(screen.getByRole('radio', { name: 'JSON' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add channel' }))
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'data-oncall',
        url: 'https://hooks.slack.com/x',
        format: 'json',
      }),
    )
  })

  it('adds a channel in a dialog, which closes once the channel is added', async () => {
    signInAs('ADMIN')
    stub([])
    vi.spyOn(api, 'createAlertChannel').mockResolvedValue(channel())
    renderPage()
    await screen.findByText('No alert channels')
    fireEvent.click(screen.getByRole('button', { name: 'New channel' }))
    const dialog = screen.getByRole('dialog', { name: 'New alert channel' })
    expect(within(dialog).getByRole('button', { name: 'Add channel' })).toBeDisabled()
    fireEvent.change(within(dialog).getByLabelText('Name *'), { target: { value: 'oncall' } })
    fireEvent.change(within(dialog).getByLabelText('Webhook URL *'), {
      target: { value: 'https://h.example/x' },
    })
    fireEvent.submit(within(dialog).getByLabelText('Name *').closest('form')!)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('takes the webhook URL in a masked field: it is a credential', async () => {
    signInAs('ADMIN')
    stub([])
    renderPage()
    await screen.findByText('No alert channels')
    fireEvent.click(screen.getByRole('button', { name: 'New channel' }))
    expect(screen.getByLabelText('Webhook URL *')).toHaveAttribute('type', 'password')
  })

  it('sends a test alert and says when it failed', async () => {
    signInAs('ADMIN')
    stub()
    const test = vi
      .spyOn(api, 'testAlertChannel')
      .mockResolvedValue({ ok: false, error: 'The webhook answered HTTP 404' })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Send a test alert to data-oncall' }))
    await waitFor(() => expect(test).toHaveBeenCalledWith('c1'))
    expect(await screen.findByText('data-oncall: The webhook answered HTTP 404')).toBeInTheDocument()
  })

  it('turns a channel off', async () => {
    signInAs('ADMIN')
    stub()
    const update = vi.spyOn(api, 'updateAlertChannel').mockResolvedValue(channel({ enabled: false }))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Turn off data-oncall' }))
    await waitFor(() => expect(update).toHaveBeenCalledWith('c1', { enabled: false }))
  })

  it('changes the webhook URL in a dialog that keeps the URL typed when it is refused', async () => {
    signInAs('ADMIN')
    stub()
    const update = vi
      .spyOn(api, 'updateAlertChannel')
      .mockRejectedValueOnce(new ApiError(422, 'Enter an https URL'))
      .mockResolvedValueOnce(channel())
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Change the webhook URL of data-oncall' }))
    const dialog = screen.getByRole('dialog', { name: 'Change webhook URL' })
    const save = within(dialog).getByRole('button', { name: 'Change URL' }) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.change(within(dialog).getByLabelText('New webhook URL *'), {
      target: { value: '  https://hooks.example.com/new  ' },
    })
    fireEvent.click(save)
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Enter an https URL')
    expect(within(dialog).getByLabelText('New webhook URL *')).toHaveValue(
      '  https://hooks.example.com/new  ',
    )
    fireEvent.click(save)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(update).toHaveBeenLastCalledWith('c1', { url: 'https://hooks.example.com/new' })
  })

  it('changes the webhook URL on Enter in its field', async () => {
    // #282: the dialog was not a form, so Enter did nothing.
    signInAs('ADMIN')
    stub()
    const update = vi.spyOn(api, 'updateAlertChannel').mockResolvedValue(channel())
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Change the webhook URL of data-oncall' }))
    const field = screen.getByLabelText('New webhook URL *')
    fireEvent.change(field, { target: { value: 'https://hooks.example.com/new' } })
    fireEvent.submit(field.closest('form')!)
    await waitFor(() => expect(update).toHaveBeenCalledWith('c1', { url: 'https://hooks.example.com/new' }))
  })

  // It closed before the request and toasted a refusal; it stays open now, as a pipeline delete's.
  it('deletes a channel from the dialog, which keeps a refusal', async () => {
    signInAs('ADMIN')
    stub()
    const del = vi
      .spyOn(api, 'deleteAlertChannel')
      .mockRejectedValueOnce(new ApiError(403, 'Missing permission: alerts:delete'))
      .mockResolvedValueOnce(undefined)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete data-oncall' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete alert channel' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Missing permission: alerts:delete')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(del).toHaveBeenCalledTimes(2)
  })

  it('offers only what the role allows', async () => {
    signInAs(['alerts:view'])
    stub()
    renderPage()
    await screen.findByText('data-oncall', { selector: 'td.grow' })
    expect(screen.queryByRole('button', { name: 'New channel' })).toBeNull()
    expect(screen.queryByRole('button', { name: /Send a test alert/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Delete/ })).toBeNull()
  })

  it('keeps each table to its own request: a failed list of sent alerts leaves the channels loading', async () => {
    // #282: both tables read the page's combined error.
    signInAs('ADMIN')
    vi.spyOn(api, 'listAlertChannels').mockReturnValue(new Promise<never>(() => {}))
    vi.spyOn(api, 'listAlertDeliveries').mockRejectedValue(new Error('boom'))
    renderPage()
    expect(await screen.findByText(/boom/)).toBeInTheDocument()
    expect(screen.getAllByText('Loading…')).toHaveLength(1)
  })

  it('filters the sent alerts by status, asked of the server, and offers to clear a filter matching nothing', async () => {
    // #290: finding the alerts that weren't delivered meant paging through all of them.
    signInAs('ADMIN')
    stub()
    const list = vi.mocked(api.listAlertDeliveries)
    renderPage()
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, status: undefined }))

    list.mockResolvedValue({ items: [], total: 0 })
    fireEvent.click(screen.getByRole('combobox', { name: 'Filter sent alerts by status' }))
    fireEvent.click(await screen.findByRole('option', { name: 'Not delivered' }))
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, status: 'failed' }))
    expect(await screen.findByText('No alerts match this filter')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }))
    await waitFor(() => expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, status: undefined }))
  })

  it('says what an empty channel list means', async () => {
    signInAs('ADMIN')
    stub([], [])
    renderPage()
    expect(await screen.findByText('No alert channels')).toBeInTheDocument()
    expect(screen.getByText(/failures are only visible here/)).toBeInTheDocument()
    expect(screen.getByText('No alerts yet')).toBeInTheDocument()
  })
})

describe('Alerts follows a delivery waiting to be sent', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('asks again while a listed delivery is pending, and stops once none is', async () => {
    // #290: a delivery shown Pending never changed without a reload, unlike a run in flight.
    signInAs('ADMIN')
    vi.spyOn(api, 'listAlertChannels').mockResolvedValue([channel()])
    const list = vi
      .spyOn(api, 'listAlertDeliveries')
      .mockResolvedValueOnce({ items: [delivery({ status: 'pending' })], total: 1 })
      .mockResolvedValue({ items: [delivery({ status: 'sent' })], total: 1 })
    renderPage()
    await screen.findByText('Pending')
    expect(list).toHaveBeenCalledTimes(1)

    // Every 15 seconds, not a run's 3: a send waiting out a backoff changes nothing in between.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(14_000)
    })
    expect(list).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(await screen.findByText('Sent')).toBeInTheDocument()
    expect(list).toHaveBeenCalledTimes(2)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(45_000)
    })
    expect(list).toHaveBeenCalledTimes(2)
  })
})
