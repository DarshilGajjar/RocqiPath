import { Count, Stage, Swap, Window, type Act } from '../../kit'
import { cells, outline, Tissue } from '../rq-shared/tissue'
import './count.css'

// count_cells on a CD8 slide: the DAB-positive cells are found in the field,
// then the report's totals roll. A second slide comes in on the conveyor.

const TW = 440
const TH = 300
const N = 190
const POS = 0.16

const SLIDES = [
  { name: 'case-014_CD8.svs', seed: 31, total: 12486, area: 29.84 },
  { name: 'case-015_CD8.svs', seed: 58, total: 8133, area: 24.11 },
]
// The track ends on a copy of the first slide, so the loop can snap back unseen.
const TRACK = [SLIDES[0], SLIDES[1], SLIDES[0]]

type S = { tile: number; found: number; shown: number; instant: boolean }

// Opens on a finished count, so the first frame and the poster tell the story.
const initial: S = { tile: 0, found: 0, shown: 0, instant: false }
const POSTER = initial

async function next(a: Act<S>, tile: number) {
  await a.set({ tile })
  await a.wait(1300)
  await a.set({ found: tile })
  await a.wait(1500)
  await a.set({ shown: tile % 2 })
  await a.wait(2600)
}

async function script(a: Act<S>) {
  await a.wait(1600)
  await next(a, 1)
  await next(a, 2)
  // The copy of slide one is on screen with the same detections: snap back to it unseen.
  await a.snap({ tile: 0, found: 0, instant: true })
  await a.snap({ instant: false })
}

// Only the cells inside the tissue outline are drawn, so only those get a ring.
let ctx: CanvasRenderingContext2D | null = null
function positives(seed: number) {
  ctx ??= document.createElement('canvas').getContext('2d')
  const shape = new Path2D(outline(seed, TW / 2, TH / 2, Math.min(TW, TH) * 0.42))
  return cells(seed + 7, TW, TH, N, POS).filter((c) => c.pos && (!ctx || ctx.isPointInPath(shape, c.x, c.y)))
}

export function RqCount() {
  return (
    <Stage width={720} height={400} compact={{ below: 600, width: 358, height: 470 }} initial={initial} poster={POSTER} script={script} accent="#7a2f68" className="rq-count">
      {(s) => {
        const data = SLIDES[s.shown]
        return (
          <>
            <Window url="127.0.0.1:8765" className="rq-count__win">
              <div className="rq-viewer">
                <div className="rq-viewer__bar">
                  <Swap id={TRACK[s.tile].name} className="rq-viewer__name">
                    {TRACK[s.tile].name}
                  </Swap>
                  <span className="rq-viewer__zoom">20×</span>
                </div>
                <div className="rq-viewer__view">
                  <div className="rq-track" data-instant={s.instant || undefined} style={{ transform: `translateX(${-s.tile * 100}%)` }}>
                    {TRACK.map((slide, i) => (
                      <div key={i} className="rq-tile">
                        <div className="rq-tile__img">
                          <Tissue stain="ihc" seed={slide.seed} w={TW} h={TH} n={N} positive={POS} />
                          <svg viewBox={`0 0 ${TW} ${TH}`} width={TW} height={TH} className="rq-rings" data-show={s.found === i || undefined} aria-hidden>
                            {positives(slide.seed).map((c, j) => (
                              <circle key={j} cx={c.x} cy={c.y} r={c.rx * 1.25 + 4} style={{ transitionDelay: `${j * 28}ms` }} />
                            ))}
                          </svg>
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className="rq-scale">
                    <i />
                    200 µm
                  </div>
                </div>
              </div>
            </Window>

            <div className="rq-report">
              <div className="rq-report__head">
                <span className="rq-report__title">CD8+ cells</span>
                <Swap id={data.name} className="rq-report__slide">
                  {data.name}
                </Swap>
              </div>
              <div className="rq-report__big">
                <Count value={data.total} />
              </div>
              <div className="rq-report__rows">
                <div className="rq-report__row">
                  <span>Tissue area</span>
                  <span className="rq-report__val">
                    <Count value={data.area} format={(n) => n.toFixed(2)} />
                    <span className="ss-count__unit"> mm²</span>
                  </span>
                </div>
                <div className="rq-report__row">
                  <span>Density</span>
                  <span className="rq-report__val">
                    <Count value={data.total / data.area} format={(n) => n.toFixed(1)} />
                    <span className="ss-count__unit"> /mm²</span>
                  </span>
                </div>
              </div>
            </div>
          </>
        )
      }}
    </Stage>
  )
}
