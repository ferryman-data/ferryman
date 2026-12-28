import { render, screen } from '@testing-library/react'
import { lazy } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ChartBoundary, PageBoundary } from './ErrorBoundary'

beforeEach(() => {
  // React logs what a boundary caught.
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => {
  vi.restoreAllMocks()
})

it('keeps the rest of the page when a chart’s file cannot be loaded', async () => {
  const Chart = lazy(() => Promise.reject(new TypeError('Failed to fetch dynamically imported module')))
  render(
    <>
      <h1>Overview</h1>
      <ChartBoundary loading={<p>Loading the chart</p>}>
        <Chart />
      </ChartBoundary>
    </>,
  )
  expect(await screen.findByRole('alert')).toHaveTextContent('The charts could not be shown')
  expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Overview' })).toBeInTheDocument()
})

it('says so, with a heading, when a page fails, and starts again under another key', () => {
  const Broken = (): never => {
    throw new Error('no')
  }
  const { rerender } = render(
    <PageBoundary key="/a">
      <Broken />
    </PageBoundary>,
  )
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Something went wrong')
  expect(screen.getByRole('alert')).toHaveTextContent('This page could not be shown')
  rerender(
    <PageBoundary key="/b">
      <h1>Runs</h1>
    </PageBoundary>,
  )
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs')
})
