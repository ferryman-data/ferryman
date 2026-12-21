// The Current background's long wave bands, behind every signed-in page. Drawn here and not in
// the stylesheet because the app's CSP refuses a `data:` image; the stylesheet shows it only
// for `data-background='current'` and colors it (`--env-wave`).
export default function Backdrop() {
  return (
    <svg
      className="backdrop"
      viewBox="0 0 1440 900"
      preserveAspectRatio="none"
      aria-hidden="true"
      fill="currentColor"
    >
      <path d="M0 0H1440V150C1180 250 900 110 600 180C380 232 160 214 0 170Z" />
      <path d="M0 470C220 400 470 560 740 500C990 444 1210 350 1440 430V900H0Z" />
      <path d="M0 610C280 540 540 690 820 624C1070 566 1270 520 1440 566V900H0Z" />
      <path d="M0 740C250 700 560 800 860 742C1110 694 1300 664 1440 704V900H0Z" />
      <path d="M0 842C300 812 620 880 920 840C1160 808 1320 800 1440 822V900H0Z" />
    </svg>
  )
}
