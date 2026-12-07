# RSI Report (US edition)

A static site that screens US stocks whose daily RSI(14) is at or below 20,
every trading day. Published at https://godhane.github.io/rsi-report-us/

- Coverage: NASDAQ / NYSE / AMEX listed stocks (OTC excluded),
  market cap ≥ $100M, price ≥ $1, sorted by RSI ascending, up to 100 stocks
- Each stock shows a rule-based risk badge (financial metrics only),
  a chart-shape badge, and daily (~6 months) / weekly (~2 years) charts
- Stocks that rebound 5%+ within two weeks of their bottom are tracked
  under "Rebounds after appearing"
- Daily archive pages accumulate under `report/`
- Data: TradingView Scanner (RSI, financials), Yahoo Finance (price history)
- Japanese edition: https://godhane.github.io/rsi-report/

## Setup

1. **Create the repository**
   - On GitHub, create a new public repository named `rsi-report-us`
     (no README, no .gitignore, no license — start empty).

2. **Upload the files**
   - Upload everything in this folder to the repository root, keeping the
     structure: `index.html`, `about.html`, `app.js`, `styles.css`,
     `robots.txt`, `sitemap.xml`, `data/`, `report/`, `scripts/`,
     and `.github/workflows/update.yml`.
   - Note: dragging a folder into the GitHub web uploader can drop the
     hidden `.github` folder. If `update.yml` is missing after upload,
     create it manually via "Add file → Create new file" with the path
     `.github/workflows/update.yml` (keep the leading dot) and paste the
     contents of `.github/workflows/update.yml` from this folder.

3. **Allow the workflow to commit**
   - Repository → Settings → Actions → General → Workflow permissions:
     select **Read and write permissions** and save.

4. **Enable GitHub Pages**
   - Repository → Settings → Pages → Build and deployment →
     Source: **GitHub Actions**.

5. **Run it once**
   - Repository → Actions → "RSI Report auto update" → **Run workflow**.
   - When it succeeds, the site is live at
     https://godhane.github.io/rsi-report-us/

After that, the workflow runs automatically on weekdays at 22:00 UTC
(after the US market close in both daylight saving and standard time),
regenerates the data, commits it, and redeploys the site. Pushing changes
to `index.html`, `app.js`, `styles.css`, `scripts/**`, or
`.github/workflows/**` also triggers a redeploy.

## Local run

```
python3 scripts/generate.py
```

Requires only the Python 3 standard library. This regenerates
`data/data.json`, `data/history.json`, `data/archives.json`,
`report/<date>.html`, `report/index.html`, `sitemap.xml`, and the SEO
snapshot inside `index.html`.

## Google Analytics (optional)

Set `GA_ID` in `scripts/generate.py` to your GA4 measurement ID
(e.g. `"G-XXXXXXXXXX"`) and re-run the generator. The gtag.js snippet is
embedded on every page (top, about, and archive pages). An empty `GA_ID`
disables analytics entirely.

## Notes

- Risk badges use financial metrics only; no exchange delisting or
  deficiency watchlist is applied (see `about.html`).
- This site is for information only and is not investment advice.
