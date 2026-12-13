"""One-off probe: which newswire RSS feeds and article pages are reachable from GitHub Actions."""
import json, os, re, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEEDS = {
 "newswire_ca_all": "https://www.newswire.ca/rss/news-releases-list.rss",
 "newswire_ca_fin": "https://www.newswire.ca/rss/financial-services-latest-news/financial-services-latest-news-list.rss",
 "prnewswire_all": "https://www.prnewswire.com/rss/news-releases-list.rss",
 "gnw_canada": "https://www.globenewswire.com/RssFeed/country/Canada/feedTitle/GlobeNewswire%20-%20News%20from%20Canada",
 "gnw_public": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
 "gnw_keyword": "https://www.globenewswire.com/RssFeed/keyword/bought%20deal/feedTitle/GlobeNewswire%20-%20bought%20deal",
 "newsfile_all": "https://feeds.newsfilecorp.com/feed/news",
 "newsfile_rss": "https://www.newsfilecorp.com/feed",
 "businesswire_ca": "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEFpRWQ==",
 "gnews_bought": "https://news.google.com/rss/search?q=%22bought%20deal%22%20when:3d&hl=en-CA&gl=CA&ceid=CA:en",
}
PAGES = {
 "gnw_article": "https://www.globenewswire.com/news-release/2026/12/10/3419641/0/en/chartwell-retirement-residences-to-acquire-portfolio-of-27-retirement-residences-for-2-55-billion-from-psp-investments-and-announces-750-million-bought-deal-offering-of-trust-units.html",
 "newswire_article": "https://www.newswire.ca/news-releases/bird-announces-closing-of-253-million-bought-deal-public-offering-of-common-shares-and-the-exercise-in-full-of-over-allotment-option-897611270.html",
 "newsfile_article": "https://www.newsfilecorp.com/release/327300/Elevate-Service-Group-Announces-Upsize-of-Bought-Deal-LIFE-Offering-to-18-Million",
}
UA = {"User-Agent": "Mozilla/5.0 (compatible; ecm-radar/1.0; +https://github.com/omerakpinar0127/ecm-radar-CA)"}
out = {}
def fetch(u):
    req = urllib.request.Request(u, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode("utf-8", "replace")
for k, u in {**FEEDS, **PAGES}.items():
    try:
        st, body = fetch(u)
        items = len(re.findall(r"<item[ >]", body))
        out[k] = {"status": st, "bytes": len(body), "items": items,
                  "underwriter_mention": bool(re.search(r"underwriter|bookrunner", body, re.I)),
                  "first_titles": re.findall(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", body)[1:4]}
    except Exception as e:
        out[k] = {"error": str(e)[:200]}
json.dump(out, open(os.path.join(ROOT, "data", "feed_probe.json"), "w"), indent=1)
print(json.dumps(out, indent=1))
