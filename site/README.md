# RocqiPath website

A one-page site for RocqiPath, built with Vite and React. It has two animated
product demos: Studio running `rp.align`, and `rp.count_cells` on CD8 slides.

```console
cd site
npm install
npm run dev      # local preview
npm run build    # static files in site/dist
```

- `src/App.tsx`: the page and its content (taken from the main README, pyproject and `how_to_use/`).
- `src/demos/`: the two animated demos. `REHEARSAL.md` says what was checked.
- `src/kit/`: the Stageshow UI kit the demos are built on (MIT, see `src/kit/LICENSE`).

The tissue images in the demos are drawn by code, and the counts are example
values, not output from real slides.
