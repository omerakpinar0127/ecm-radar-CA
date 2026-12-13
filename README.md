# ECM Radar — Canada

Live tracker of Canadian ECM activity: recent equity deals and an IPO pipeline radar built from public signals.

Built by Omer Akpinar. Work in progress.

## How it works
- `data/deals.json`: verified Canadian equity deals (each with a source link)
- `data/pipeline.json`: IPO pipeline candidates with dated, sourced signals and a 1–5 score
- `scraper/scrape.py`: pulls newswire/news headlines via Google News RSS, classifies them with Claude (if `ANTHROPIC_API_KEY` is set) or keyword rules, and writes `data/auto.json`
- `.github/workflows/scrape.yml`: runs the scraper every 6 hours and commits the update
- `index.html`: mobile-first static site served by GitHub Pages

Public sources only. Not affiliated with any financial institution. Not investment advice.
