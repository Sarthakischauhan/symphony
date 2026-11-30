# Symphony landing page

The landing page is a standalone Next.js App Router project, like the Osmo and Somnia landing sites. It exports a static site and needs no Python service, provider credentials, or runtime API.

## Develop and deploy

```sh
cd site
npm ci
npm run dev
```

Open <http://localhost:3000>. On Vercel, set the **Root Directory** to `site` and use the **Next.js** framework preset. For another static host, run `npm run build` from `site` and publish `site/out/` (or `out/` relative to the build directory). Leave `NEXT_PUBLIC_BASE_PATH` unset unless hosting under a prefix such as `/symphony`; set it at build time, without a trailing slash.

## Demo and screenshots

The hero is an interactive replay, not a hosted shell. The buttons move through recorded TUI states; visitors can select terminal text or copy the sample prompt, test command, `/diff`, or patch. There is no editable field or model connection.

`capture/capture.py` runs the actual `CodingAgentApp` under Textual's Pilot using a scripted provider and throwaway workspace. The `demo` scene exports styled terminal rows to `app/demo-frames.json`. Other scenes export screenshots used in the feature cards.

From the repository root:

```sh
uv run python site/capture/capture.py demo       # Regenerate the interactive replay
uv run python site/capture/capture.py            # Regenerate replay and screenshot SVGs
uv run python site/capture/render.py             # Rasterize SVGs (Playwright + Chrome)
for f in site/public/shots/*.png; do ffmpeg -y -loglevel error -i "$f" -quality 90 "${f%.png}.webp" && rm "$f"; done
```

Commit the regenerated frames and images so a deployment does not need capture tooling. The logo is an exact copy of `docs/assets/symphony-logo.svg`; keep the two copies in sync if it changes. The illustrations in `public/stage/` switch with the day/night toggle.
