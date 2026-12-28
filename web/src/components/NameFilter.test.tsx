import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import NameFilter from './NameFilter'

const box = () => screen.getByRole('searchbox', { name: 'Name contains' })
const filter = (value: string, onChange = vi.fn()) => (
  <NameFilter ariaLabel="Name contains" value={value} onChange={onChange} />
)

describe('NameFilter', () => {
  it('keeps what is typed while the value it is given is still catching up', () => {
    // The address changes a render after the key: an input put back to its old value in between
    // loses the caret to the end.
    const onChange = vi.fn()
    const { rerender } = render(filter('orders', onChange))
    fireEvent.change(box(), { target: { value: 'orxders' } })
    fireEvent.change(box(), { target: { value: 'orxyders' } })
    expect(onChange).toHaveBeenLastCalledWith('orxyders')
    expect(box()).toHaveValue('orxyders')
    rerender(filter('orxders', onChange))
    expect(box()).toHaveValue('orxyders')
    rerender(filter('orxyders', onChange))
    expect(box()).toHaveValue('orxyders')
  })

  it('follows a change made elsewhere, as Clear filters is', () => {
    const { rerender } = render(filter('a'))
    fireEvent.change(box(), { target: { value: 'ab' } })
    rerender(filter('ab'))
    rerender(filter(''))
    expect(box()).toHaveValue('')
    fireEvent.change(box(), { target: { value: 'c' } })
    rerender(filter('z'))
    expect(box()).toHaveValue('z')
  })
})
