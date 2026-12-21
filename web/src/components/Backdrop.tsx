// The Waves background's swell, behind every signed-in page: a few large waves, each with its
// crests at its own places and heights, never one band repeated. Drawn here and not in
// the stylesheet because the app's CSP refuses a `data:` image; the stylesheet shows it only
// for `data-background='waves'` and colors it (`--env-wave`).
export default function Backdrop() {
  return (
    <svg
      className="backdrop"
      viewBox="0 0 1440 900"
      preserveAspectRatio="none"
      aria-hidden="true"
      fill="currentColor"
    >
      <path d="M-260 232C-162 232 -104 130 130 130C455 130 536 230 672 230C769 230 828 139 1061 139C1539 139 1659 216 1858 216V0H-260Z" />
      <path d="M-150 420C-42 420 24 563 284 563C580 563 654 358 778 358C916 358 999 486 1331 486C1591 486 1656 274 1764 274V900H-150Z" />
      <path d="M-420 626C-190 626 -132 533 -36 533C152 533 265 708 717 708C913 708 962 587 1044 587C1184 587 1269 762 1606 762V900H-420Z" />
      <path d="M-60 792C72 792 152 857 470 857C676 857 727 750 813 750C974 750 1071 826 1459 826V900H-60Z" />
    </svg>
  )
}
