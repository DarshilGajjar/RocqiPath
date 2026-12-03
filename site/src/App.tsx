import { useState, type ReactNode } from 'react'
import { ArrowRight, Check, Copy, RotateCcw } from 'lucide-react'
import { RqHero } from './demos/rq-hero/RqHero'
import { RqCount } from './demos/rq-count/RqCount'

const REPO = 'https://github.com/DarshilGajjar/RocqiPath'

const WORKFLOWS = [
  { fn: 'rp.extract_tissue', cli: 'extract-tissue', what: 'Cut each piece of tissue out of whole-slide images.', extra: 'extraction', stage: 'Prepare' },
  { fn: 'rp.extract_tma', cli: 'extract-tma', what: 'Cut TMA cores out of H&E and matching IHC slides.', extra: 'extraction', stage: 'Prepare' },
  { fn: 'rp.align', cli: 'align', what: 'Register IHC slides onto H&E, with VALIS (non-rigid) or ORB.', extra: 'orb · valis', stage: 'Align' },
  { fn: 'rp.extract_patches', cli: 'extract-patches', what: 'Pixel-matched H&E / IHC patch pairs, ready for training.', extra: 'extraction', stage: 'Align' },
  { fn: 'rp.train_stain_normalizer', cli: 'train-stain-normalizer', what: 'Fit a Reinhard, Macenko or Vahadane normalizer to a target.', extra: 'stain', stage: 'Normalize' },
  { fn: 'rp.normalize_stain', cli: 'normalize-stain', what: 'Apply a trained normalizer across a cohort of patches.', extra: 'stain', stage: 'Normalize' },
  { fn: 'rp.count_cells', cli: 'count-cells', what: 'DAB-positive cell counts and density, or real vs predicted IHC.', extra: 'cellcount', stage: 'Measure' },
  { fn: 'rp.compare', cli: 'compare', what: 'H&E, true IHC and predicted IHC side by side as figures.', extra: 'viz', stage: 'Report' },
  { fn: 'rp.overlay_markers', cli: 'overlay-markers', what: 'Several IHC markers as colored masks over one section.', extra: 'viz', stage: 'Report' },
]

const EXTRAS = [
  ['extraction', 'Tissue and TMA extraction, paired patches', 'NumPy, OpenCV, pyvips, OpenSlide, Pillow'],
  ['orb', 'Contour / ORB registration and streamed OME-TIFF export', 'OpenCV, pyvips, OpenSlide'],
  ['valis', 'VALIS non-rigid registration', 'valis-wsi, plus the ORB stack'],
  ['stain', 'Reinhard, Macenko and Vahadane normalization', 'TIAToolbox, OpenCV'],
  ['cellcount', 'DAB / IHC positive-cell counting for any biomarker', 'scikit-image, OpenSlide, openpyxl'],
  ['viz', 'Grid maps, patch pairs, comparison figures', 'Matplotlib, OpenCV'],
  ['semantic', 'TIAToolbox tissue model and strict TMA-core detection', 'TIAToolbox, zarr'],
  ['studio', 'The local browser workspace', 'FastAPI, Uvicorn'],
]

const NOTEBOOKS = [
  ['00', 'Installation and API overview', 'Environment check, the one calling pattern, settings, results'],
  ['01', 'Slide inspection and magnification', 'Open slides, resolve magnification, read exact regions'],
  ['02', 'WSI and TMA tissue extraction', 'rp.extract_tissue and rp.extract_tma'],
  ['03', 'H&E / IHC alignment', 'Pairing, dry run, ORB and VALIS alignment, QC'],
  ['04', 'Paired patch extraction', 'Matched patches straight from alignment; reconstruction'],
  ['05', 'Stain normalization', 'Train and apply Reinhard, Macenko or Vahadane'],
  ['06', 'DAB-positive cell counting', 'Single, cohort and real-vs-predicted counting'],
  ['07', 'Visualization and QC', 'Patch QC, grid maps, marker overlays, comparison figures'],
  ['08', 'End-to-end H&E → CD8', 'Alignment → patches → normalization → counts, chained'],
]

const GOLDEN = ['extract_tissue', 'extract_tma', 'align_orb', 'extract_patches', 'reversible_patches', 'stain_reinhard', 'stain_macenko', 'count_single', 'count_batch', 'count_pair', 'compare', 'grid_map', 'overlay_markers']

const INSTALL = `git clone https://github.com/DarshilGajjar/RocqiPath.git
cd RocqiPath
python -m pip install -e ".[extraction,orb,stain,cellcount,viz]"`

const USAGE: Record<string, { label: string; lead: string; code: string }> = {
  python: {
    label: 'Python',
    lead: 'import rocqipath as rp. Every setting is a documented field of the workflow’s config class, so help(rp.AlignConfig) lists them.',
    code: `import rocqipath as rp

aligned = rp.align("pairs/", "results/aligned", backend="orb")
patches = rp.extract_patches(aligned, "results/patches", patch_size=512)
counts  = rp.count_cells(aligned, "results/counts", label="CD8")

for item in patches:          # a Result yields the files it wrote
    print(item)`,
  },
  cli: {
    label: 'Command line',
    lead: 'rocqipath <workflow> INPUT… OUTPUT --setting value. --help shows the common settings, --help-all every one, and --config reads a TOML file.',
    code: `rocqipath list                       # what is installed and ready
rocqipath info slides/case-014_HE.svs

rocqipath align pairs/ results/aligned --backend orb
rocqipath extract-patches results/aligned results/patches --patch-size 512
rocqipath count-cells results/aligned results/counts --label CD8

rocqipath align --help-all           # every setting
rocqipath align pairs/ out/ --config align.toml`,
  },
  studio: {
    label: 'Studio',
    lead: 'A local slide library, viewer, workflow forms and job history in your browser. Nothing leaves your machine.',
    code: `python -m pip install -e ".[studio]"
rocqipath studio

# then open http://127.0.0.1:8765`,
  },
  notebooks: {
    label: 'Notebooks',
    lead: 'how_to_use/ walks through every workflow. Each notebook starts with a Parameters cell, and the slow steps sit behind RUN_* switches.',
    code: `python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[extraction,orb,stain,cellcount,viz]"
python -m pip install jupyterlab
jupyter lab how_to_use/`,
  },
}

export function App() {
  return (
    <>
      <Header />
      <main>
        <Hero />
        <Pattern />
        <Workflows />
        <Counting />
        <Usage />
        <Install />
        <Notebooks />
        <Trust />
      </main>
      <Footer />
    </>
  )
}

function Header() {
  return (
    <header className="nav">
      <div className="wrap nav__in">
        <a className="brand" href="#top" aria-label="RocqiPath home">
          <img src="./mark.png" alt="" width={30} height={32} />
          <span className="brand__word">
            Rocqi<b>Path</b>
          </span>
        </a>
        <nav className="nav__links" aria-label="Sections">
          <a href="#workflows">Workflows</a>
          <a href="#usage">Usage</a>
          <a href="#install">Install</a>
          <a href="#notebooks">Notebooks</a>
          <a className="nav__gh" href={REPO} target="_blank" rel="noreferrer">
            GitHub
          </a>
        </nav>
      </div>
    </header>
  )
}

function Hero() {
  const [run, setRun] = useState(0)
  return (
    <section className="hero" id="top">
      <div className="wrap">
        <p className="eyebrow">
          <span className="pill">v2.0.0</span> Python 3.10 · 3.11 · computational pathology
        </p>
        <h1>
          Whole-slide images,
          <br />
          from scanner to figure.
        </h1>
        <p className="lead">
          RocqiPath cuts out tissue and TMA cores, aligns IHC slides onto H&amp;E, extracts matched patch pairs, normalizes stains, counts DAB-positive cells and makes QC and
          publication figures, all from one Python library.
        </p>
        <div className="hero__actions">
          <a className="btn btn--primary" href="#install">
            Install <ArrowRight size={16} aria-hidden />
          </a>
          <a className="btn" href={REPO} target="_blank" rel="noreferrer">
            View the source
          </a>
        </div>
      </div>
      <div className="wrap wrap--wide hero__demo">
        <div className="demo-frame">
          <RqHero key={run} />
        </div>
        <div className="demo-caption">
          <span>
            <b>RocqiPath Studio</b> runs the same <code>rp.align</code> you call from Python: switch the backend to ORB, run it, and the CD8 slide’s outline registers onto the H&amp;E.
          </span>
          <button type="button" className="replay" onClick={() => setRun((n) => n + 1)}>
            <RotateCcw size={14} aria-hidden /> Replay
          </button>
        </div>
      </div>
    </section>
  )
}

function Pattern() {
  return (
    <section className="section">
      <div className="wrap split">
        <div>
          <p className="kicker">One calling pattern</p>
          <h2>Learn one function, and you know all of them.</h2>
          <p>
            Every workflow is called the same way, <code>rp.&lt;workflow&gt;(inputs, output_dir, **settings)</code>, and returns a <code>Result</code> listing the files it produced.
          </p>
          <p>A workflow’s result, or its output folder, can be the next workflow’s input. Chaining alignment into patches into counts is three lines.</p>
          <ul className="ticks">
            <li>
              <Check size={16} aria-hidden />
              <span>Settings are fields of each workflow’s config class: <code>rp.AlignConfig</code>, <code>rp.CountCellsConfig</code>, and the rest.</span>
            </li>
            <li>
              <Check size={16} aria-hidden />
              <span>Nothing heavy is imported until it is used, so <code>import rocqipath</code> works with no optional dependencies installed.</span>
            </li>
            <li>
              <Check size={16} aria-hidden />
              <span>Errors are typed: <code>SlideNotFoundError</code>, <code>RegistrationQualityError</code>, <code>DependencyError</code>.</span>
            </li>
          </ul>
        </div>
        <CodeBlock
          title="pipeline.py"
          code={`import rocqipath as rp

aligned = rp.align("pairs/", "results/aligned", backend="orb")
patches = rp.extract_patches(aligned, "results/patches", patch_size=512)
counts  = rp.count_cells(aligned, "results/counts", label="CD8")`}
        />
      </div>
    </section>
  )
}

function Workflows() {
  return (
    <section className="section section--tint" id="workflows">
      <div className="wrap">
        <p className="kicker">Workflows</p>
        <h2>Nine workflows, from raw slide to result.</h2>
        <p className="section__lead">Each one is a Python function and a command. Install only the extras for the ones you use.</p>
        <div className="wf-grid">
          {WORKFLOWS.map((w) => (
            <article key={w.fn} className="wf">
              <div className="wf__top">
                <span className="wf__stage">{w.stage}</span>
                <span className="wf__extra">[{w.extra}]</span>
              </div>
              <h3>
                <code>{w.fn}</code>
              </h3>
              <p>{w.what}</p>
              <div className="wf__cli">
                <span aria-hidden>$</span> rocqipath {w.cli}
              </div>
            </article>
          ))}
        </div>
      </div>
    </section>
  )
}

function Counting() {
  return (
    <section className="section">
      <div className="wrap split split--demo">
        <div className="demo-frame demo-frame--md">
          <RqCount />
        </div>
        <div>
          <p className="kicker">Measure</p>
          <h2>Count DAB-positive cells across a whole cohort.</h2>
          <p>
            <code>rp.count_cells</code> works for any IHC biomarker. A color gate finds brown pixels, and a per-patch Otsu threshold separates positive cells from background.
          </p>
          <dl className="facts">
            <div>
              <dt>Per slide</dt>
              <dd>Total positive cells, tissue area in mm², density in cells/mm² and positivity.</dd>
            </div>
            <div>
              <dt>Per cohort</dt>
              <dd>An Excel workbook with per-patch counts, thresholds and summary statistics.</dd>
            </div>
            <div>
              <dt>Real vs predicted</dt>
              <dd>Compare a stained slide with a virtually stained one, patch by patch.</dd>
            </div>
          </dl>
        </div>
      </div>
    </section>
  )
}

function Usage() {
  const keys = Object.keys(USAGE)
  const [tab, setTab] = useState(keys[0])
  const u = USAGE[tab]
  return (
    <section className="section section--tint" id="usage">
      <div className="wrap">
        <p className="kicker">Four ways in</p>
        <h2>Script it, run it from a shell, or click through it.</h2>
        <div className="tabs" role="tablist" aria-label="Ways to use RocqiPath">
          {keys.map((k) => (
            <button key={k} type="button" role="tab" id={`tab-${k}`} aria-selected={k === tab} aria-controls="usage-panel" className="tab" onClick={() => setTab(k)}>
              {USAGE[k].label}
            </button>
          ))}
        </div>
        <div className="usage" role="tabpanel" id="usage-panel" aria-labelledby={`tab-${tab}`}>
          <p className="usage__lead">{u.lead}</p>
          <CodeBlock title={u.label} code={u.code} />
        </div>
      </div>
    </section>
  )
}

function Install() {
  return (
    <section className="section" id="install">
      <div className="wrap split">
        <div>
          <p className="kicker">Install</p>
          <h2>Install the base, then add the extras you need.</h2>
          <p>
            RocqiPath supports 64-bit Python 3.10 and 3.11. Use <code>valis</code> instead of, or with, <code>orb</code> for non-rigid alignment.
          </p>
          <p>
            OpenSlide and libvips are native libraries. If your system does not have them, <code>python -m pip install openslide-bin "pyvips[binary]"</code> installs both. Then <code>rocqipath list</code>{' '}
            shows what is ready.
          </p>
        </div>
        <CodeBlock title="Terminal" code={INSTALL} />
      </div>
      <div className="wrap">
        <div className="table-wrap">
          <table className="extras">
            <thead>
              <tr>
                <th scope="col">Extra</th>
                <th scope="col">For</th>
                <th scope="col">Brings in</th>
              </tr>
            </thead>
            <tbody>
              {EXTRAS.map(([name, use, deps]) => (
                <tr key={name}>
                  <td>
                    <code>[{name}]</code>
                  </td>
                  <td>{use}</td>
                  <td className="muted">{deps}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}

function Notebooks() {
  return (
    <section className="section section--tint" id="notebooks">
      <div className="wrap">
        <p className="kicker">Learn by running it</p>
        <h2>Nine notebooks that run without private data.</h2>
        <p className="section__lead">Small synthetic examples run straight away. Point the Parameters cell at your own slides when you are ready.</p>
        <ol className="nb">
          {NOTEBOOKS.map(([n, title, what]) => (
            <li key={n}>
              <span className="nb__n">{n}</span>
              <div>
                <b>{title}</b>
                <span>{what}</span>
              </div>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}

function Trust() {
  return (
    <section className="section">
      <div className="wrap trio">
        <div className="card">
          <p className="kicker">Tested</p>
          <h3>Results can’t change silently.</h3>
          <p>The suite runs every workflow on small synthetic slides and compares the outputs with recorded snapshots, so a refactor that changes a result fails.</p>
          <div className="chips">
            {GOLDEN.map((g) => (
              <span key={g} className="chip">
                {g}
              </span>
            ))}
          </div>
        </div>
        <div className="card">
          <p className="kicker">Patient data</p>
          <h3>Keep slides out of the repository.</h3>
          <p>Whole-slide images and filenames may contain patient information. Keep data outside the repository, and don’t attach it to public issues. Studio runs on your own machine.</p>
        </div>
        <div className="card">
          <p className="kicker">License</p>
          <h3>All rights reserved, for now.</h3>
          <p>
            No open-source license has been chosen yet. Read the{' '}
            <a href={`${REPO}/blob/main/LICENSE`} target="_blank" rel="noreferrer">
              LICENSE
            </a>{' '}
            for the current terms before you reuse the code.
          </p>
        </div>
      </div>
    </section>
  )
}

function Footer() {
  return (
    <footer className="foot">
      <div className="wrap foot__in">
        <span className="brand">
          <img src="./mark.png" alt="" width={22} height={23} />
          <span className="brand__word">
            Rocqi<b>Path</b>
          </span>
        </span>
        <span className="muted">Whole-slide image processing for computational pathology · by Darshil Gajjar</span>
        <a href={REPO} target="_blank" rel="noreferrer">
          github.com/DarshilGajjar/RocqiPath
        </a>
      </div>
    </footer>
  )
}

function CodeBlock({ title, code }: { title: string; code: string }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      // The viewer may block the clipboard; selecting the code lets people copy by hand.
      const range = document.createRange()
      const node = document.getElementById(`code-${title}`)
      if (node) {
        range.selectNodeContents(node)
        window.getSelection()?.removeAllRanges()
        window.getSelection()?.addRange(range)
      }
    }
  }
  return (
    <figure className="code">
      <figcaption>
        <span>{title}</span>
        <button type="button" onClick={copy} aria-label={`Copy ${title} code`}>
          {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </figcaption>
      <pre id={`code-${title}`}>
        <Highlight code={code} />
      </pre>
    </figure>
  )
}

// A small Python/shell highlighter: strings, comments, keywords.
function Highlight({ code }: { code: string }): ReactNode {
  const out: ReactNode[] = []
  const re = /(#[^\n]*)|("[^"\n]*")|\b(import|as|for|in|from|def|return)\b|\b(rp|rocqipath|python|pip|git|cd|jupyter|source)\b/g
  let last = 0
  let m: RegExpExecArray | null
  let i = 0
  while ((m = re.exec(code))) {
    if (m.index > last) out.push(code.slice(last, m.index))
    const cls = m[1] ? 'c' : m[2] ? 's' : m[3] ? 'k' : 'n'
    out.push(
      <span key={i++} className={`t-${cls}`}>
        {m[0]}
      </span>,
    )
    last = m.index + m[0].length
  }
  out.push(code.slice(last))
  return <code>{out}</code>
}
