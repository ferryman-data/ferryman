export const PAGE_SIZES = [10, 25, 50, 100]
export const DEFAULT_PAGE_SIZE = 10

export function pageCount(total: number, pageSize: number): number {
  return Math.max(1, Math.ceil(total / pageSize))
}

// 1-based, inclusive row numbers for the "x–y of N" label. Zeroes when empty.
export function pageRange(
  page: number,
  pageSize: number,
  total: number,
): { from: number; to: number } {
  if (total <= 0) return { from: 0, to: 0 }
  // A page past the end (a filter shrank the result under it) reads as the last page, not
  // "21–15 of 15".
  const current = Math.min(Math.max(page, 1), pageCount(total, pageSize))
  const from = (current - 1) * pageSize + 1
  return { from, to: Math.min(current * pageSize, total) }
}
