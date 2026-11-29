import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { JobRunStep, JobStep } from '../api/client'
import JobFlow from './JobFlow'

const pipeline = (name: string, over: Partial<JobStep> = {}): JobStep => ({
  kind: 'PIPELINE',
  pipeline_id: name,
  pipeline_name: name,
  pipeline_status: 'ACTIVE',
  writes_to: { namespace: 'dst', table: name, separator: '.' },
  ...over,
})
const sql = (name: string, over: Partial<JobStep> = {}): JobStep => ({
  kind: 'SQL',
  name,
  connection_name: 'warehouse',
  ...over,
})
const ran = (step: JobStep, status: string, over: Partial<JobRunStep> = {}): JobRunStep => ({
  ...step,
  status,
  attempts: [],
  ...over,
})

const draw = (steps: (JobStep | JobRunStep)[]) =>
  render(
    <MemoryRouter>
      <JobFlow steps={steps} label="Flow" />
    </MemoryRouter>,
  )
const lines = (kind = '') => document.querySelectorAll(`path.flow-line${kind}`)
const card = (name: string) => screen.getByText(name).closest('.flow-card')!

describe('JobFlow', () => {
  it('keeps the steps of a group in the job’s order, and joins each to each of the next group’s', () => {
    draw([pipeline('c'), pipeline('a', { with_previous: true }), sql('x'), sql('y', { with_previous: true })])
    const first = within(screen.getByRole('list', { name: 'Steps 1 and 2, together' })).getAllByRole(
      'listitem',
    )
    expect(first.map((li) => li.textContent)).toEqual(['cwrites dst.c', 'awrites dst.a'])
    expect(parseFloat(first[0].style.top)).toBeLessThan(parseFloat(first[1].style.top))
    expect(lines()).toHaveLength(4)
    // A job's own steps have no status: every line is plain.
    expect(lines('.pending')).toHaveLength(0)
    expect(lines('.active')).toHaveLength(0)
  })

  it('dots the lines into a step a run has not reached, and moves those into one running', () => {
    draw([ran(pipeline('a'), 'SUCCEEDED'), ran(sql('x'), 'RUNNING'), ran(sql('y'), 'PENDING')])
    expect(lines('.active')).toHaveLength(1)
    expect(lines('.pending')).toHaveLength(1)
    expect(card('x')).toHaveClass('running')
    expect(card('y')).toHaveClass('ahead')
    expect(card('a')).not.toHaveClass('ahead')
  })

  it('shows a queued step as neither running nor moving: it has not started', () => {
    draw([ran(pipeline('a'), 'SUCCEEDED'), ran(sql('x'), 'QUEUED')])
    expect(lines('.active')).toHaveLength(0)
    expect(card('x')).not.toHaveClass('running')
  })

  it('keeps a line’s tone while its card is followed', () => {
    draw([ran(pipeline('a'), 'SUCCEEDED'), ran(sql('x'), 'RUNNING'), ran(sql('y'), 'PENDING')])
    fireEvent.mouseEnter(card('x').closest('li')!)
    expect(lines('.active.on')).toHaveLength(1)
    expect(lines('.pending.on')).toHaveLength(1)
    const end = lines('.pending.on')[0]
      .getAttribute('marker-end')!
      .match(/#(.+)\)$/)![1]
    expect(document.getElementById(end)).toHaveClass('pending-on')
  })

  it('outlines a failed step, and holds one that waits on a person', () => {
    draw([
      ran(pipeline('a'), 'FAILED'),
      ran(pipeline('b'), 'RUNNING', { waiting_on: 'its pipeline is paused' }),
      ran(sql('x'), 'NOT_RUN'),
    ])
    expect(card('a')).toHaveClass('fail')
    expect(card('b')).toHaveClass('held')
    expect(card('b')).not.toHaveClass('running')
    expect(within(card('b') as HTMLElement).getByText('Waiting')).toBeInTheDocument()
    expect(lines('.active')).toHaveLength(0)
  })

  it('says a pipeline that is not active on the job’s own flow', () => {
    draw([pipeline('a', { pipeline_status: 'PAUSED' })])
    expect(card('a')).toHaveClass('held')
    expect(within(card('a') as HTMLElement).getByText('Paused')).toBeInTheDocument()
  })
})
