import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ReadOptionFields from './ReadOptionFields'

const schema = {
  properties: {
    page_size: {
      type: 'integer',
      title: 'Documents per request',
      minimum: 1,
      maximum: 1000,
      default: 1000,
      description: 'The most documents one request reads.',
    },
  },
}

it('gives a whole number as a number, and what does not fit as it was typed', () => {
  const onChange = vi.fn()
  const { rerender } = render(
    <ReadOptionFields schema={schema} values={{ page_size: 1000 }} onChange={onChange} />,
  )
  const field = screen.getByRole('spinbutton', { name: 'Documents per request' })
  expect(field).toHaveValue(1000)
  expect(field).toHaveAccessibleDescription('The most documents one request reads.')

  fireEvent.change(field, { target: { value: '250' } })
  expect(onChange).toHaveBeenLastCalledWith('page_size', 250)

  fireEvent.change(field, { target: { value: '5000' } })
  expect(onChange).toHaveBeenLastCalledWith('page_size', '5000')
  rerender(<ReadOptionFields schema={schema} values={{ page_size: '5000' }} onChange={onChange} />)
  expect(field).toBeInvalid()
})
