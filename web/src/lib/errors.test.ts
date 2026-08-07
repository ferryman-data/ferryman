import { describe, expect, it } from 'vitest'
import { errorMessage, loadFailed } from './errors'
import { ApiError } from '../api/client'

describe('errorMessage', () => {
  it('uses an Error message', () => {
    expect(errorMessage(new Error('boom'))).toBe('boom')
  })

  it('surfaces the API detail, which is what the server puts in ApiError', () => {
    expect(errorMessage(new ApiError(409, 'Pipeline has a run in progress'))).toBe(
      'Pipeline has a run in progress',
    )
  })

  it('accepts a bare string', () => {
    expect(errorMessage('nope')).toBe('nope')
  })

  it('falls back for empty or non-error values', () => {
    expect(errorMessage(new Error(''))).toBe('Something went wrong')
    expect(errorMessage(undefined)).toBe('Something went wrong')
    expect(errorMessage({})).toBe('Something went wrong')
    expect(errorMessage(null, 'custom')).toBe('custom')
  })
})

describe('loadFailed', () => {
  it('names what failed to load', () => {
    expect(loadFailed('pipelines', new Error('503'))).toBe('Could not load pipelines: 503')
  })
})
