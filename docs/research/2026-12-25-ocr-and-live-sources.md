# Reading pages locally, and free live sources (25 Dec 2026)

## Page reading
- RapidOCR 3.10.1 (https://github.com/RapidAI/RapidOCR): the wheel includes PP-OCRv6 small models (31 MB). Tried here: about
  1 second a page on the cloud machine's CPU, right on clean printed English at 0, 4, 90 and 180 degrees. Not tried: real
  phone photos, Dhruva's PC, handwriting.
- Its Hindi (Devanagari) model is a separate download from modelscope.cn, so it isn't used.
- Not chosen: Tesseract, which needs its own Windows installer.

## Live sources
- Open-Meteo: no key, under 10,000 calls a day, nonprofits without ads or subscriptions count as non-commercial, CC BY 4.0
  (https://open-meteo.com/en/terms).
- Frankfurter v1: `https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR`; ECB rates, updated around 16:00 CET on
  working days; v1 is deprecated but "will continue to work" (https://frankfurter.dev/v1/).
- Google News RSS: `https://news.google.com/rss` and `/rss/search?q=`, with `hl`, `gl` and `ceid` for the India edition
  (https://www.aakashweb.com/articles/google-news-rss-feed-url/). No official documentation, so it could change.
- Wikipedia: the action API (`https://en.wikipedia.org/w/api.php`), one call for search and summary.
- Live scores, share prices, traffic: no free source with clear permission was found.

## What the live services really answered (25 Dec, from the cloud machine)
- All five answered in the shapes the code expects.
- Open-Meteo's place index knows Indian cities by today's names only ("Bangalore" is a suburb of Karachi, "Gurgaon" a
  hamlet), and lists airports and near-matches ("Leh" gives Le Havre first). `RENAMED` and `Lookups.place` handle this.
- Wikipedia limits anonymous requests by network address: it refused several with code 429 on the shared cloud address.
