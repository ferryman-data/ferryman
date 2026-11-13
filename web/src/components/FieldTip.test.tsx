import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import FieldTip from './FieldTip'

describe('FieldTip', () => {
  it('is put away by Escape without moving focus, and comes back when focus returns', () => {
    // #318: shown by CSS alone, it could only be dismissed by moving the pointer or focus away
    // (WCAG 1.4.13).
    render(<FieldTip id="tip" about="Port" text="The port the server listens on" />)
    const button = screen.getByRole('button', { name: 'About Port' })
    const wrap = button.parentElement!
    const outer = vi.fn()
    document.addEventListener('keydown', outer)

    fireEvent.focus(button)
    expect(wrap.className).toBe('tip-wrap')
    fireEvent.keyDown(button, { key: 'Escape' })

    expect(wrap.className).toBe('tip-wrap dismissed')
    // Escape closed the tip alone: nothing behind it (a dialog) heard the key.
    expect(outer).not.toHaveBeenCalled()
    // Still the field's description, shown or not.
    expect(screen.getByRole('tooltip', { hidden: true }).textContent).toBe('The port the server listens on')
    fireEvent.blur(button)
    fireEvent.focus(button)
    expect(wrap.className).toBe('tip-wrap')
    document.removeEventListener('keydown', outer)
  })

  it('is put away by Escape while only hovered, until the pointer leaves', () => {
    render(<FieldTip id="tip" about="Port" text="The port" />)
    const wrap = screen.getByRole('button', { name: 'About Port' }).parentElement!

    fireEvent.mouseEnter(wrap)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(wrap.className).toBe('tip-wrap dismissed')
    fireEvent.mouseLeave(wrap)
    fireEvent.mouseEnter(wrap)
    expect(wrap.className).toBe('tip-wrap')
  })

  it('leaves Escape alone while it is not shown', () => {
    render(<FieldTip id="tip" about="Port" text="The port" />)
    const outer = vi.fn()
    document.addEventListener('keydown', outer)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(outer).toHaveBeenCalledTimes(1)
    document.removeEventListener('keydown', outer)
  })
})
