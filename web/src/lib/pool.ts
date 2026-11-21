// Runs `work` over `items`, at most `limit` at once, and resolves when every item has settled.
// One item's rejection never stops the others: the work reports its own failures (a row's
// result), so there is nothing here to reject with.
export async function runPool<T>(items: T[], limit: number, work: (item: T) => Promise<void>): Promise<void> {
  let next = 0
  const worker = async () => {
    while (next < items.length) {
      const item = items[next++]
      try {
        await work(item)
      } catch {
        // The work's own to report.
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(Math.max(limit, 1), items.length) }, worker))
}
