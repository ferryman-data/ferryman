import { describe, expect, it, vi } from 'vitest'
import { workQueue } from './pool'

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

describe('workQueue', () => {
  it('never has more than its limit out, however many times work is added', async () => {
    const gates = Array.from({ length: 6 }, deferred)
    const started: number[] = []
    const queue = workQueue<number>(2, {
      wanted: () => true,
      work: (i) => {
        started.push(i)
        return gates[i].promise
      },
    })
    queue.add([0, 1, 2])
    queue.add([3, 4, 5])
    await tick()
    expect(started).toEqual([0, 1])
    gates[0].resolve()
    await tick()
    expect(started).toEqual([0, 1, 2])
    gates[1].resolve()
    gates[2].resolve()
    await tick()
    expect(started).toEqual([0, 1, 2, 3, 4])
  })

  it('drops, unworked, an item no longer wanted when its turn comes', async () => {
    const gate = deferred()
    let wanted = true
    const work = vi.fn((i: number) => (i === 0 ? gate.promise : Promise.resolve()))
    const dropped = vi.fn()
    const queue = workQueue<number>(1, { wanted: () => wanted, work, dropped })
    queue.add([0, 1, 2])
    await tick()
    wanted = false
    gate.resolve()
    await tick()
    expect(work.mock.calls.map((c) => c[0])).toEqual([0])
    expect(dropped.mock.calls.map((c) => c[0])).toEqual([1, 2])
  })

  it('goes on with the rest when one item rejects', async () => {
    const seen: number[] = []
    const queue = workQueue<number>(1, {
      wanted: () => true,
      work: async (i) => {
        seen.push(i)
        if (i === 1) throw new Error('boom')
      },
    })
    queue.add([0, 1, 2])
    await tick()
    await tick()
    expect(seen).toEqual([0, 1, 2])
  })

  it('forgets what it holds when cleared, without touching what is out', async () => {
    const gate = deferred()
    const work = vi.fn((i: number) => (i === 0 ? gate.promise : Promise.resolve()))
    const queue = workQueue<number>(1, { wanted: () => true, work })
    queue.add([0, 1, 2])
    await tick()
    queue.clear()
    gate.resolve()
    await tick()
    queue.add([3])
    await tick()
    expect(work.mock.calls.map((c) => c[0])).toEqual([0, 3])
  })
})
