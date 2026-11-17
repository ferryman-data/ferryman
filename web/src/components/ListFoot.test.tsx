import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import ListFoot from './ListFoot'

describe('ListFoot', () => {
  it('says nothing until the list has loaded', () => {
    const { container } = render(<ListFoot shown={0} total={null} noun={['role', 'roles']} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('counts the whole list, in the singular for one', () => {
    expect(render(<ListFoot shown={1} total={1} noun={['role', 'roles']} />).container).toHaveTextContent(
      /^1 role$/,
    )
    expect(
      render(<ListFoot shown={1200} total={1200} noun={['user', 'users']} />).container,
    ).toHaveTextContent(/^1,200 users$/)
  })

  it('says how many of them a filter shows, and the chosen order', () => {
    const { container } = render(
      <ListFoot shown={2} total={24} noun={['pipeline', 'pipelines']} order="Name, A to Z" />,
    )
    expect(container).toHaveTextContent('2 of 24 pipelines')
    expect(container).toHaveTextContent('Sorted: Name, A to Z')
  })
})
