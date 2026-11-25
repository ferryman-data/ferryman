# Ferryman logo

The Ferryman logo, recolored from the file the designer delivered (`ferryman-vector-original.svg`, kept as it came) to the app's own palette (`web/src/index.css`).

| Part | Delivered | Here, light page | Here, dark page | The app's token |
|---|---|---|---|---|
| The figure, the boat and the word | navy `#0a203a` | `#14160f` | `#f3f4f6` | `--text` |
| The arc | purple `#7139ff` | `#446d0e` | `#b6f53d` | `--accent` |
| The water | blue `#0799f5` | `#43463c` | `#aab1bd` | `--text-2` |

The delivered navy disappears on the app's dark page; the theme's text color can't.

The file is a pixel trace of a 1536×512 image, not drawn vector art, so it shows stepped edges when drawn very large. The mark here is the delivered figure, boat, arc and water without the word, in a square box (`viewBox="81.5 64 400 400"`).

## Files

- `ferryman-mark.svg`, `ferryman-mark-on-dark.svg`: the mark, on a light and on a dark page.
- `ferryman-lockup.svg`, `ferryman-lockup-on-dark.svg`: the mark and the word.
- `ferryman-vector-original.svg`: the delivered file, unchanged.

## Where copies are used

The SPA and the guide build only from their own folders, so these are copied, not linked. Change one, change the others:

- `web/public/favicon.svg`, `docs/site/public/favicon.svg` and `engine/src/ferryman/api/docs_assets/favicon.svg` (the API's `/docs` and `/redoc` pages; a test holds it to the SPA's): the mark in the light colors, the dark ones in a dark browser (`prefers-color-scheme`).
- `web/src/components/BrandMark.tsx`: the mark's and the word's paths, colored by the `--brand-*` tokens, so they follow the app's theme: `BrandMark` (the mark) and `BrandLogo` (the mark and the word, on the sign-in card).
- `docs/site/public/logo.svg`, `logo-dark.svg`: the mark, the guide's nav logo.
- `README.md`: `ferryman-lockup.svg` and `ferryman-lockup-on-dark.svg`, linked from here.
