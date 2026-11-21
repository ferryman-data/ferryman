import { describe, expect, it } from 'vitest'
import { runPool } from './pool'

// A piece of work the test settles by hand.
function deferred() {
  let resolve!: () => void
  let reject!: (e: Error) => void
  const promise = new Promise<void>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const tick = () => new Promise((r) => setTimeout(r, 0))

describe('runPool', () => {
  it('never has more than its limit in flight, and starts the next as one finishes', async () => {
    const gates = [deferred(), deferred(), deferred(), deferred(), deferred()]
    const started: number[] = []
    const done = runPool([0, 1, 2, 3, 4], 2, (i) => {
      started.push(i)
      return gates[i].promise
    })
    await tick()
    expect(started).toEqual([0, 1])
    gates[0].resolve()
    await tick()
    expect(started).toEqual([0, 1, 2])
    gates[1].resolve()
    gates[2].resolve()
    await tick()
    expect(started).toEqual([0, 1, 2, 3, 4])
    gates[3].resolve()
    gates[4].resolve()
    await done
  })

  it('resolves only after every item has settled', async () => {
    const gates = [deferred(), deferred()]
    let finished = false
    const done = runPool([0, 1], 4, (i) => gates[i].promise).then(() => {
      finished = true
    })
    gates[0].resolve()
    await tick()
    expect(finished).toBe(false)
    gates[1].resolve()
    await done
    expect(finished).toBe(true)
  })

  it('goes on with the rest when one item rejects', async () => {
    const seen: number[] = []
    await runPool([0, 1, 2], 1, async (i) => {
      seen.push(i)
      if (i === 1) throw new Error('boom')
    })
    expect(seen).toEqual([0, 1, 2])
  })

  it('resolves at once for nothing to do', async () => {
    await expect(runPool([], 4, async () => {})).resolves.toBeUndefined()
  })
})
