// Procedural tissue sections for the RocqiPath demos: a tissue outline with
// nuclei, stained as H&E (pink stroma, purple nuclei) or IHC (pale
// hematoxylin, brown DAB-positive cells). Seeded, so every render matches.

export function rng(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s + 0x6d2b79f5) >>> 0
    let t = s
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/** A smooth closed outline around (cx, cy): radius r with seeded wobble. */
export function outline(seed: number, cx: number, cy: number, r: number, wobble = 0.22, points = 11) {
  const rand = rng(seed)
  const pts = Array.from({ length: points }, (_, i) => {
    const a = (i / points) * Math.PI * 2
    const k = 1 + (rand() - 0.5) * 2 * wobble
    return [cx + Math.cos(a) * r * k * 1.12, cy + Math.sin(a) * r * k * 0.92] as const
  })
  // Catmull-Rom through the points, as cubic beziers
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`
  for (let i = 0; i < points; i++) {
    const p0 = pts[(i - 1 + points) % points], p1 = pts[i], p2 = pts[(i + 1) % points], p3 = pts[(i + 2) % points]
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6]
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6]
    d += ` C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`
  }
  return d + 'Z'
}

export type Cell = { x: number; y: number; rx: number; ry: number; rot: number; pos: boolean }

/** Cells scattered inside a w×h box, kept to an ellipse so they sit in the tissue. */
export function cells(seed: number, w: number, h: number, n: number, positive = 0) {
  const rand = rng(seed)
  const out: Cell[] = []
  while (out.length < n) {
    const x = rand() * w, y = rand() * h
    const dx = (x - w / 2) / (w * 0.44), dy = (y - h / 2) / (h * 0.4)
    if (dx * dx + dy * dy > 1) continue
    const size = 1.6 + rand() * 1.8
    out.push({ x, y, rx: size * (1 + rand() * 0.5), ry: size, rot: rand() * 180, pos: rand() < positive })
  }
  return out
}

const HE = { tissue: '#f2c4d6', edge: '#e3a3c0', stroma: '#e9adc8', nucleus: '#6a3a8a' }
const IHC = { tissue: '#eef0f6', edge: '#cfd5e6', stroma: '#dfe3ef', nucleus: '#8c9cc4', dab: '#8b4a1c' }

export function Tissue({ stain, seed, w, h, n = 140, positive = 0.18, className, show }: { stain: 'he' | 'ihc'; seed: number; w: number; h: number; n?: number; positive?: number; className?: string; show?: (c: Cell, i: number) => boolean }) {
  const c = stain === 'he' ? HE : IHC
  const path = outline(seed, w / 2, h / 2, Math.min(w, h) * 0.42)
  const list = cells(seed + 7, w, h, n, stain === 'ihc' ? positive : 0)
  const fibres = cells(seed + 13, w, h, 26)
  return (
    <svg className={className} viewBox={`0 0 ${w} ${h}`} width={w} height={h} aria-hidden>
      <defs>
        <clipPath id={`rq-clip-${stain}-${seed}`}>
          <path d={path} />
        </clipPath>
      </defs>
      <path d={path} fill={c.tissue} stroke={c.edge} strokeWidth={1.2} />
      <g clipPath={`url(#rq-clip-${stain}-${seed})`}>
        {fibres.map((f, i) => (
          <ellipse key={i} cx={f.x} cy={f.y} rx={f.rx * 7} ry={f.ry * 1.6} transform={`rotate(${f.rot} ${f.x} ${f.y})`} fill={c.stroma} />
        ))}
        {list.map((cell, i) =>
          show && !show(cell, i) ? null : (
            <ellipse
              key={i}
              cx={cell.x}
              cy={cell.y}
              rx={cell.pos ? cell.rx * 1.25 : cell.rx}
              ry={cell.pos ? cell.ry * 1.25 : cell.ry}
              transform={`rotate(${cell.rot} ${cell.x} ${cell.y})`}
              fill={cell.pos ? IHC.dab : c.nucleus}
              opacity={cell.pos ? 0.92 : 0.78}
            />
          ),
        )}
      </g>
    </svg>
  )
}
