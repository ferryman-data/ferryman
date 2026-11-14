// Rows as CSV text (RFC 4180): every cell quoted, quotes doubled, CRLF between rows.
//
// A cell a spreadsheet would read as a formula (it starts with =, +, - or @, or with a tab or a
// carriage return before one) is led by an apostrophe, so an exported name can't run as one when
// the file is opened.
export function toCsv(header: string[], rows: (string | number | null)[][]): string {
  const cell = (value: string | number | null) => {
    const text = value === null ? '' : String(value)
    const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text
    return `"${safe.replaceAll('"', '""')}"`
  }
  return [header, ...rows].map((row) => row.map(cell).join(',')).join('\r\n') + '\r\n'
}

// Hands the browser a file to save. The link is made and clicked here because a download has no
// element of its own on the page; the object URL is released once the click has gone.
export function saveText(name: string, text: string, type = 'text/csv;charset=utf-8'): void {
  // A byte-order mark, so a spreadsheet reads the file as UTF-8 and not its own code page.
  const url = URL.createObjectURL(new Blob(['﻿', text], { type }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}
