// Length in UTF-8 bytes, which is how a database counts an identifier: "é" is two.
export function byteLength(text: string): number {
  return new TextEncoder().encode(text).length
}
