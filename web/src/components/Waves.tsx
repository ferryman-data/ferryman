import { WAVE_EDGES, WAVES_HEIGHT, WAVES_WIDTH, wavesFill } from '../lib/waves'

// The water behind the sign-in card (className "login-waves") and behind the app's pages
// ("app-waves"): the same five layers on both, colored in index.css (.waves). Each layer but the
// nearest has a faint glint along its crest, and the nearest the crest line, each drawn with its
// layer so a nearer wave covers it. Decoration, still, hidden from assistive tech.
export default function Waves({ className }: { className: 'login-waves' | 'app-waves' }) {
  const last = WAVE_EDGES.length - 1
  return (
    <svg
      className={`waves ${className}`}
      viewBox={`0 0 ${WAVES_WIDTH} ${WAVES_HEIGHT}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      {WAVE_EDGES.map((edge, i) => (
        <g key={i}>
          <path className={`wave-${i + 1}`} d={wavesFill(edge)} />
          <path className={i === last ? 'crest' : 'glint'} d={edge} />
        </g>
      ))}
    </svg>
  )
}
