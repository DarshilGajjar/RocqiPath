import { Badge, Button, Caret, Check, Meter, Roll, Segmented, Stage, States, Window, type Act } from '../../kit'
import { outline, Tissue } from '../rq-shared/tissue'
import './hero.css'

// RocqiPath Studio's Run page: switch Align to the ORB backend, run it, and
// watch the IHC slide's outline register onto the H&E section.

type Phase = 'idle' | 'running' | 'done'
type S = { backend: number; phase: Phase; progress: number }

const initial: S = { backend: 0, phase: 'idle', progress: 0 }
const POSTER: S = { backend: 1, phase: 'done', progress: 1 }

const TW = 210
const TH = 150
const SEED = 14
const CONTOUR = outline(SEED, TW / 2, TH / 2, Math.min(TW, TH) * 0.42)

async function script(a: Act<S>) {
  await a.wait(900)
  await a.move({ at: 'orb', x: 0.82, y: 0.72 })
  await a.wait(250)
  await a.click()
  await a.set({ backend: 1 })
  await a.wait(500)
  await a.move({ at: 'run', x: 0.88, y: 0.7 })
  await a.wait(250)
  await a.click()
  await a.set({ phase: 'running', progress: 0.08 })
  a.mark('running')
  await a.move('rest')
  await a.wait(500)
  await a.set({ progress: 0.46 })
  await a.wait(800)
  await a.set({ progress: 0.82 })
  await a.wait(800)
  await a.set({ progress: 1 })
  await a.wait(450)
  await a.set({ phase: 'done' })
  a.mark('done')
  await a.wait(2600)
}


export function RqHero() {
  return (
    <Stage
      width={1000}
      height={520}
      compact={{ below: 640, width: 358, height: 413 }}
      initial={initial}
      poster={POSTER}
      script={script}
      play="once"
      accent="#7a2f68"
      fidelity="realistic"
      cursor={{ at: { wide: { x: 950, y: 330 }, compact: { x: 300, y: 64 } } }}
      className="rq-hero"
    >
      {(s, _rect, layout) => {
        const wide = layout === 'wide'
        const panel = (
          <section className={wide ? 'rq-panel' : 'rq-panel rq-hero__card'}>
            <div className="rq-panel__title">Align</div>
            <div className="rq-panel__lead">Register IHC slides onto H&amp;E</div>
            <div className="rq-panel__body">
              <div className="rq-form">
                {wide && (
                  <>
                    <Label>Inputs</Label>
                    <div className="rq-inputs">
                      <div className="rq-inputs__row">
                        <i data-stain="he" />
                        case-014_HE.svs
                      </div>
                      <div className="rq-inputs__row">
                        <i data-stain="ihc" />
                        case-014_CD8.svs
                      </div>
                    </div>
                    <Label>Output folder</Label>
                    <div className="rq-field">results/aligned</div>
                  </>
                )}
                <Label>Backend</Label>
                <Segmented items={['VALIS', 'ORB']} value={s.backend} targets={['valis', 'orb']} cursor="pointer" className="rq-seg" />
                <div className="rq-run">
                  <Button
                    variant="primary"
                    data-target="run"
                    data-cursor="pointer"
                    icon={s.phase === 'idle' ? undefined : <Check on={s.phase === 'done'} pending={s.phase === 'running'} size={14} />}
                  >
                    {s.phase === 'idle' ? 'Run Align' : s.phase === 'running' ? 'Running' : 'Done'}
                  </Button>
                </div>
              </div>
              <Preview s={s} />
            </div>
          </section>
        )
        return (
          <>
            {!wide && panel}
            {wide && <Window url="127.0.0.1:8765" className="rq-hero__win">
              <div className="rq-app">
                {wide && <Sidebar running={s.phase === 'running'} />}
                <main className="rq-main">
                  {wide && <div className="rq-page-title">Run a workflow</div>}
                  <div className="rq-grid">
                    {panel}
                  </div>
                </main>
              </div>
            </Window>}
            {wide && (
              <Window chrome="terminal" title="python" lights="grey" className="rq-term">
                <div>
                  <span className="dim">&gt;&gt;&gt; </span>import rocqipath as rp
                </div>
                <div>
                  <span className="dim">&gt;&gt;&gt; </span>rp.align(&quot;pairs/&quot;,
                </div>
                <div>
                  <span className="dim">... </span>  &quot;results/aligned&quot;,
                </div>
                <div>
                  <span className="dim">... </span>  backend=<Roll className="rq-term__val">{s.backend ? '"orb"' : '"valis"'}</Roll>)<Caret />
                </div>
              </Window>
            )}
            <span data-target="rest" style={{ position: 'absolute', left: wide ? 950 : 300, top: wide ? 330 : 64 }} />
          </>
        )
      }}
    </Stage>
  )
}

function Label({ children }: { children: string }) {
  return <div className="rq-label">{children}</div>
}

function Sidebar({ running }: { running: boolean }) {
  return (
    <aside className="rq-side">
      <div className="rq-side__brand">
        RocqiPath <span>Studio</span>
      </div>
      <div className="rq-side__sub">Local pathology workspace</div>
      <div className="rq-side__nav">
        {['Library', 'Viewer', 'Run workflow', 'Jobs'].map((n) => (
          <div key={n} className="rq-side__item" data-on={n === 'Run workflow' || undefined}>
            {n}
            {n === 'Jobs' && <span className="rq-side__pulse" data-show={running || undefined} />}
          </div>
        ))}
      </div>
      <div className="rq-side__foot">
        v2.0.0
        <br />
        ~/pathology/workspace
      </div>
    </aside>
  )
}

function Preview({ s }: { s: S }) {
  const aligned = s.phase !== 'idle'
  return (
    <div className="rq-preview">
      <div className="rq-preview__img">
        <Badge className="rq-preview__badge" tone={s.phase === 'done' ? 'success' : s.phase === 'running' ? 'accent' : 'neutral'}>
          <Roll variant="fade">{s.phase === 'done' ? 'Aligned' : s.phase === 'running' ? 'Registering' : 'Not aligned'}</Roll>
        </Badge>
        <div className="rq-preview__frame">
        <Tissue stain="he" seed={SEED} w={TW} h={TH} n={140} />
        <svg className="rq-contour" viewBox={`0 0 ${TW} ${TH}`} width={TW} height={TH} data-aligned={aligned || undefined} aria-hidden>
          <path d={CONTOUR} />
        </svg>
        </div>
      </div>
      <div className="rq-preview__foot" data-wide-only>
        <span className="rq-key">
          <i className="rq-key__he" />
          H&amp;E
        </span>
        <span className="rq-key">
          <i className="rq-key__ihc" />
          CD8 outline
        </span>
      </div>
      <States
        value={s.phase === 'done' ? 'done' : 'meter'}
        align="start"
        className="rq-preview__status"
        data-wide-only
        states={{
          meter: <Meter value={s.progress} className="rq-meter" data-hidden={s.phase === 'idle' || undefined} />,
          done: <span className="rq-files">Written to results/aligned</span>,
        }}
      />
    </div>
  )
}
