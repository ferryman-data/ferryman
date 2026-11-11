// Every link to a heading in the built guide names an id its page has. VitePress fails the
// build on a link to a page that doesn't exist, and checks no anchor.
import { readdirSync, readFileSync, existsSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const dist = join(dirname(fileURLToPath(import.meta.url)), '.vitepress', 'dist')
const pages = readdirSync(dist, { recursive: true })
  .filter((f) => f.endsWith('.html'))
  .map((f) => join(dist, f))
const ids = new Map(
  pages.map((page) => [page, new Set([...readFileSync(page, 'utf8').matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]))]),
)
// The site's base path, as the built pages link to their own assets.
const base = (readFileSync(join(dist, 'index.html'), 'utf8').match(/href="(\/[^"]*?)assets\//) ?? [, '/'])[1]

const broken = []
for (const page of pages) {
  for (const [, href] of readFileSync(page, 'utf8').matchAll(/<a\s[^>]*?href="([^"]+)"/g)) {
    const [path, fragment] = href.replace(/&amp;/g, '&').split('#')
    if (!fragment || /^[a-z][a-z0-9+.-]*:|^\/\//i.test(path)) continue
    let target = page
    if (path) {
      const file = path.startsWith(base) ? join(dist, path.slice(base.length)) : resolve(dirname(page), path)
      target = [file, `${file}.html`, join(file, 'index.html')].find((f) => f.endsWith('.html') && existsSync(f))
      // A link out of the guide (the changelog's, to the repository) is not this check's.
      if (!target) continue
    }
    if (!ids.get(target)?.has(decodeURIComponent(fragment))) {
      broken.push(`${relative(dist, page)}: ${href}`)
    }
  }
}
if (broken.length) {
  console.error(`Links to a heading that isn't there:\n  ${broken.join('\n  ')}`)
  process.exit(1)
}
console.log(`anchors: ${pages.length} pages checked`)
