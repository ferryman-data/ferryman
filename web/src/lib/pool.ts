// One queue of work, at most `limit` of it out at once however many times work is added: the
// bound holds across every `add`, which a pool started per batch can't promise. An item is asked
// about when its turn comes, and dropped unworked if it is no longer wanted (a request for a
// setup or a source left behind). One item's rejection never stops the others: the work reports
// its own failures.
export interface WorkQueue<T> {
  add: (items: T[]) => void
  // Forgets what is waiting; what is already out runs to its end.
  clear: () => void
}

export function workQueue<T>(
  limit: number,
  o: {
    wanted: (item: T) => boolean
    work: (item: T) => Promise<void>
    dropped?: (item: T) => void
  },
): WorkQueue<T> {
  let waiting: T[] = []
  let out = 0
  const pump = () => {
    while (out < limit && waiting.length > 0) {
      const item = waiting.shift() as T
      if (!o.wanted(item)) {
        o.dropped?.(item)
        continue
      }
      out++
      o.work(item)
        .catch(() => {
          // The work's own to report.
        })
        .then(() => {
          out--
          pump()
        })
    }
  }
  return {
    add: (items) => {
      waiting.push(...items)
      pump()
    },
    clear: () => {
      waiting = []
    },
  }
}
