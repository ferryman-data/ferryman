import { afterEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import DensityToggle from '../components/DensityToggle'
import { loadDensity } from './density'

const root = () => document.documentElement.getAttribute('data-density')

afterEach(() => {
  localStorage.clear()
  loadDensity(null)
})

describe('row density', () => {
  it('starts comfortable, and pressing Compact makes every table compact and remembers it for this user', () => {
    loadDensity('u1')
    render(<DensityToggle />)
    const toggle = screen.getByRole('button', { name: 'Compact' })
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(root()).toBeNull()

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(root()).toBe('compact')
    expect(localStorage.getItem('dr-density:u1')).toBe('compact')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(root()).toBeNull()
    expect(localStorage.getItem('dr-density:u1')).toBe('comfortable')
  })

  it('gives each user their own choice, and none once signed out', () => {
    localStorage.setItem('dr-density:u1', 'compact')
    loadDensity('u1')
    expect(root()).toBe('compact')
    loadDensity('u2')
    expect(root()).toBeNull()
    loadDensity('u1')
    expect(root()).toBe('compact')
    loadDensity(null)
    expect(root()).toBeNull()
  })

  it('keeps every toggle on screen in step', () => {
    loadDensity('u1')
    render(
      <>
        <DensityToggle />
        <DensityToggle />
      </>,
    )
    fireEvent.click(screen.getAllByRole('button', { name: 'Compact' })[0])
    for (const b of screen.getAllByRole('button', { name: 'Compact' }))
      expect(b).toHaveAttribute('aria-pressed', 'true')
  })
})
