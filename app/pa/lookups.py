"""Live answers from free public services, no key and no AI (ADR-0024).

  weather and air    Open-Meteo (free for nonprofits, under 10,000 calls a day; data CC BY 4.0)
  headlines          Google News' public feeds, India edition
  money              Frankfurter (European Central Bank rates, one a working day)
  what something is  Wikipedia

Only the place, topic, currency or name asked about leaves the computer: never the message, who asked, or anything from
the records. What comes back is shown as it is, with its source; never treated as an instruction or as a fact of ours.
"""

from __future__ import annotations

import html
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

from app.pa.reminders import find_date

IST = timezone(timedelta(hours=5, minutes=30))
TIMEOUT = 6.0
MAX_BODY = 2_000_000
GEO = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
NEWS = "https://news.google.com/rss"
RATES = "https://api.frankfurter.dev/v1/latest"
WIKI = "https://en.wikipedia.org/w/api.php"
FORECAST_DAYS = 16
HOME_STATE = "National Capital Territory of Delhi"      # Dwarka means the one in Delhi

SKY = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "cloudy",
    45: "fog",
    48: "freezing fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "violent showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with hail",
    99: "thunderstorm with hail",
}
# The place index knows Indian cities by today's names only: "Bangalore" is a suburb of Karachi to it.
RENAMED = {"bangalore": "Bengaluru", "gurgaon": "Gurugram", "bombay": "Mumbai", "calcutta": "Kolkata",
           "madras": "Chennai",
           "mysore": "Mysuru", "mangalore": "Mangaluru", "allahabad": "Prayagraj", "cochin": "Kochi",
           "trivandrum": "Thiruvananthapuram", "pondicherry": "Puducherry", "calicut": "Kozhikode",
           "poona": "Pune", "benares": "Varanasi", "banaras": "Varanasi", "simla": "Shimla", "delhi": "New Delhi",
           "delhi ncr": "New Delhi", "ncr": "New Delhi", "hubli": "Hubballi", "belgaum": "Belagavi"}
MONEY = {
    "usd": r"us dollars?|dollars?|bucks|usd|\$",
    "inr": r"indian rupees?|rupees?|rupaye|rs\.?|inr|₹",
    "eur": r"euros?|eur|€",
    "gbp": r"(?:british )?pounds?|sterling|gbp|£",
    "jpy": r"(?:japanese )?yen|jpy",
    "sgd": r"singapore dollars?|sgd",
    "aud": r"australian dollars?|aud",
    "cad": r"canadian dollars?|cad",
    "chf": r"swiss francs?|chf",
    "cny": r"(?:chinese )?yuan|cny|rmb",
}
_CUR = "|".join(f"(?:{w})" for w in sorted(MONEY.values(), key=len, reverse=True))


class LookupFailed(Exception):
    """Said to the person as it is."""


@dataclass
class Ask:
    kind: str  # weather, air, news, money, wiki, cricket
    what: str = ""  # place, topic or name ("" = the usual one)
    day: date | None = None
    days: int = 1
    rain: bool = False
    amount: float = 1.0
    frm: str = ""
    to: str = ""


# -- understanding the question --------------------------------------------------------------------------------
_SKY = r"(?:weather|mausam|temperature|forecast)"
_AIR = r"(?:aqi|air quality|air pollution|pollution(?: level)?|air)"
_ASK = r"(?:what(?:'s| is| will)?|whats|how(?:'s| is| will)?|tell me|show me|check|give me|get me)"
WEATHER = re.compile(
    rf"(?:{_ASK} )?(?:be )?(?:the |today's |tomorrow's |current )*(?:weather )?{_SKY}(?: forecast| report| update)?"
    r"(?: (?:look(?:ing)?(?: like)?|going to be|be like|be|like|is|right now|now|outside|"
    r"kaisa|kaisi|kya|hai|hoga|rahega))*"
    r"(?P<tail>(?: .+)?)|"
    r"(?:(?:aaj|kal|parso) )+(?:ka |ki )?(?:mausam|weather)(?: (?:kaisa|kya|hai|hoga|rahega))*(?P<tail2>(?: .+)?)"
)
RAIN = re.compile(
    r"(?:will|is|does) it (?:be |going to |gonna |look like )*(?:rain(?:ing|y)?|snow(?:ing)?|storm(?:y)?|hot|cold|"
    r"sunny|cloudy|foggy|humid)(?P<tail>(?: .+)?)|"
    r"(?:do|should|will) i (?:need to |need |carry |take |bring )+(?:an |my )?(?:umbrella|raincoat|jacket)"
    r"(?P<tail2>(?: .+)?)|(?:any |chance of |chances of )*rain(?P<tail3>(?: .+)?)|"
    r"(?:kya )?(?:(?:aaj|kal|parso) )?(?:barish|baarish)"
    r"(?: (?:hogi|hoga|hai|aayegi|ho rahi))+(?: kya)?(?P<tail4>(?: .+)?)"
)
AIRQ = re.compile(
    rf"(?:{_ASK} )?(?:the |today's |current )*{_AIR}(?: (?:like|level|is|right now|now|outside|kitna|kya|hai))*"
    r"(?P<tail>(?: .+)?)"
)
# "delhi weather", "kal delhi ka mausam"
PLACE_FIRST = re.compile(
    r"(?P<day>(?:aaj|kal|parso) )?(?P<place>[^\W\d_]{3,20}(?: [^\W\d_]{3,20})?)(?: ka| ki)? "
    r"(?P<kind>weather|mausam|aqi|air quality)(?: (?:forecast|kaisa|kya|hai|hoga|rahega))*"
    r"(?P<after>(?: (?:today|tomorrow|now|this week|this weekend))?)"
)
NOT_PLACE = re.compile(
    r"\b(?:make|write|share|post|add|good|bad|nice|hot|cold|great|check|any|some|build|with|and|for|"
    r"stop|cancel|remember|find|buy|terrible|lovely|awful|beautiful|crazy)\b"
)
WEEK = re.compile(r"\b(?:this |the |next |coming )*(week(?:end)?|(?P<n>\d{1,2}) days)\b")
FILLER = re.compile(
    r"\b(?:today|tonight|now|right now|currently|this (?:morning|afternoon|evening)|aaj|hai|hoga|please|"
    r"outside|here|there|like|be)\b"
)
NEWS_ON = re.compile(
    r"(?:(?:any|find|get|show|give|tell|bring|read|fetch|what(?:'s| is| are)?|check)(?: me| us)? )?(?:the |some |all )*"
    r"(?:latest |recent |new |top |breaking |today's |current )*(?:news|headlines)(?: stories| today)? "
    r"(?:about|on|for|regarding|around|from|in) (?P<topic>.{2,80})|"
    r"what(?:'s| is) (?:happening|new|going on) (?:in|with) (?P<topic2>india|delhi|the world|education|tech(?:nology)?|"
    r"science|sports?|ai)|(?P<topic3>[\w' ]{2,40}) (?:news|headlines|ki khabar(?:ein)?)(?: today)?"
)
NEWS_TOP = re.compile(
    r"(?:(?:show|give|tell|read|get|what(?:'s| is| are)?)(?: me)? )?(?:the |today's |top |latest |main |"
    r"news |india |indian |world )*headlines(?: today)?|what(?:'s| is) in the news(?: today)?|"
    r"(?:top|outside|world|india|national) news(?: today)?|(?:aaj ki )?(?:taza )?khabar(?:ein)?"
)
OURS = re.compile(r"\b(?:us|our|ours|we|you|me|my|for me|the team|leads?|sponsors?)\b")
NOT_NEWS = {
    "any",
    "good",
    "bad",
    "great",
    "big",
    "the",
    "what",
    "what's",
    "whats",
    "some",
    "our",
    "my",
    "new",
    "latest",
    "more",
    "sad",
    "happy",
    "share",
    "press",
    "post",
    "make",
    "write",
    "add",
    "no",
    "is there any",
    "team",
}
MONEY_ASK = re.compile(
    rf"(?:(?:convert|change|how much(?: is| are)?|what(?:'s| is| are)|whats) )?(?:the )?(?P<n>[\d,]+(?:\.\d+)?)?\s*"
    rf"(?:an? )?(?P<k>k|thousand|lakhs?|million|crores?)?\s*(?P<a>{_CUR})\s*(?P<n2>[\d,]+(?:\.\d+)?)?\s*"
    rf"(?:to|in|into|worth in|=|equals?)\s*(?:how many )?(?P<b>{_CUR})(?: (?:today|now|right now))?"
)
MONEY_RATE = re.compile(
    rf"(?:{_ASK} )?(?:the |today's |current )*(?:exchange )?(?:(?P<a>{_CUR})(?: (?:to|vs|and) (?P<b>{_CUR}))? "
    rf"(?:exchange )?(?:rate|price|value)|(?:exchange )?rate (?:of|for) (?:the |an? )?(?P<a2>{_CUR})"
    rf"(?: (?:to|in|vs) (?P<b2>{_CUR}))?)(?: (?:today|now|right now))?"
)
WIKI_ASK = re.compile(
    r"(?:wikipedia|wiki)[: ]+(?P<a>.{2,80})|(?:look up|lookup|search(?: the web| online| the internet| "
    r"wikipedia)?(?: for)|google) (?P<b>.{2,80}?)(?: (?:on|in) (?:wikipedia|wiki|google|the (?:web|internet)))?"
)
CRICKET = re.compile(
    r"(?:what|who|how|is|did|tell|check|show|live)\b.*\b(?:cricket|ipl|test match|t20)\b.*|"
    r"(?:cricket|ipl)(?: score| match| news)?"
)


def tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip(" .!?,")
    return re.sub(
        r"^(?:(?:hey|hi|so|ok|okay|and|please|can you|could you|do you know|tell me what|i want to know)[\s,]+)+"
        r"(?=\w)",
        "",
        text,
    )


def _when_and_where(tail: str, today: date) -> tuple[str, date | None, int] | None:
    """(place, first day, how many days) from the end of a question, or None when the rest is about something else."""
    first, days = None, 1
    m = WEEK.search(tail)
    if m:
        if m.group(1) == "weekend":
            first, days = today + timedelta(days=(5 - today.weekday()) % 7 if today.weekday() != 6 else 0), 2
            days = 1 if today.weekday() == 6 else 2
        else:
            first, days = today, min(int(m.group("n") or 7), FORECAST_DAYS)
        tail = tail[: m.start()] + " " + tail[m.end() :]
    else:
        found = find_date(tail, today)
        if found:
            first, (a, b) = found
            if (first - today).days == 7 and re.search(r"day\b", tail[a:b]) and "next" not in tail:
                first = today  # "on friday", asked on a Friday
            tail = tail[:a] + " " + tail[b:]
    tail = FILLER.sub(" ", tail)
    tail = re.sub(r"\s+", " ", tail).strip(" ,.?")
    tail = re.sub(
        r"\s+(?:in|at|on|for|over|mein|me|ka|ki)$",
        "",
        re.sub(r"^(?:(?:in|at|on|for|over|near|around|of)\s+)+(?=\w)", "", tail),
    )
    if tail in ("", "in", "at", "on", "for", "over", "of", "the", "mein", "me", "ka", "ki"):
        return "", first, days
    if re.match(
        r"(?:the|our|my|this|that)\b.*\b(?:session|workshop|event|visit|school|class|city|area|race|match)$", tail
    ):
        return "", first, days  # "for the workshop tomorrow": the usual place
    if (
        not re.fullmatch(r"[^\W\d_][\w .,'-]{1,40}", tail)
        or len(tail.split()) > 4
        or re.search(r"\b(?:the|our|my|post|about|balloon|station|project|kit|sensor|app|session|and|with|app)\b", tail)
    ):
        return None
    return tail, first, days


def _code(words: str) -> str:
    return next((c for c, w in MONEY.items() if re.fullmatch(w, words)), "")


def understand(text: str, today: date) -> Ask | None:
    """Which lookup this asks for, or None. Whole sentences only, so work and thinking aloud are never taken for one."""
    low = tidy(text)
    if not 3 <= len(low) <= 120:
        return None
    for kind, pattern in (("air", AIRQ), ("rain", RAIN), ("weather", WEATHER)):
        m = pattern.fullmatch(low)
        if m:
            tail = next((t for t in m.groups() if t), "")
            if kind != "air" and re.match(r"(?:(?:kya )?(?:aaj|kal|parso))\b", low):
                tail = re.match(r"(?:kya )?((?:(?:aaj|kal|parso) ?)+)", low).group(1) + tail
            if kind == "weather" and re.search(r"\btomorrow's\b", low):
                tail += " tomorrow"
            got = _when_and_where(tail, today)
            if got is not None and low not in ("air", "rain", "forecast", "pollution"):
                return Ask("air" if kind == "air" else "weather", got[0], got[1], got[2], rain=kind == "rain")
    m = PLACE_FIRST.fullmatch(low)
    if m and not NOT_PLACE.search(m.group("place")):
        got = _when_and_where(f"{m.group('place')} {m.group('day') or ''}{m.group('after')}", today)
        if got is not None and got[0]:
            return Ask("air" if m.group("kind").startswith(("aqi", "air")) else "weather", *got)
    m = MONEY_ASK.fullmatch(low)
    if m:
        n = float((m.group("n") or m.group("n2") or "1").replace(",", ""))
        k = (m.group("k") or "").rstrip("s")
        n *= {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "million": 1e6, "crore": 1e7}.get(k, 1)
        return Ask("money", amount=n, frm=_code(m.group("a")), to=_code(m.group("b")))
    m = MONEY_RATE.fullmatch(low)
    if m:
        a, b = _code(m.group("a") or m.group("a2")), _code(m.group("b") or m.group("b2") or "")
        return Ask("money", frm=a, to=b or ("inr" if a != "inr" else "usd"))
    if NEWS_TOP.fullmatch(low):
        return Ask("news", "world" if "world" in low else "")
    if CRICKET.fullmatch(low):
        return Ask("cricket", "cricket")
    m = NEWS_ON.fullmatch(low)
    if m:
        topic = (m.group("topic") or m.group("topic2") or m.group("topic3")).strip()
        short = m.group("topic3") is not None
        if not OURS.search(topic) and not (short and (topic.split()[0] in NOT_NEWS or len(topic.split()) > 3)):
            return Ask("news", re.sub(r"^the (?=world$)| today$", "", topic))
    m = WIKI_ASK.fullmatch(low)
    if m:
        what = (m.group("a") or m.group("b")).strip()
        return Ask("wiki", what) if not OURS.search(what) else None
    return None


# -- asking the services ------------------------------------------------------------------------------------------
class Lookups:
    def __init__(self, http: httpx.Client | None = None, city: str = "New Delhi") -> None:
        self.http = http or httpx.Client(
            timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": "arthur-assistant/1.0"}
        )
        self.city = city
        self._kept: dict[str, tuple[float, object]] = {}

    def _get(self, url: str, params: dict, service: str, keep: float, *, xml: bool = False):
        key = url + repr(sorted(params.items()))
        had = self._kept.get(key)
        if had and time.monotonic() - had[0] < keep:
            return had[1]
        try:
            r = self.http.get(url, params=params)
            if r.status_code == 429:
                raise LookupFailed(f"{service[0].upper()}{service[1:]} says too many are asking just now. "
                                   "Try again in a minute.")
            if r.status_code != 200 or len(r.content) > MAX_BODY:
                raise LookupFailed(
                    f"{service} didn't answer properly just now (code {r.status_code}). Try again in a few minutes."
                )
            out = r.text if xml else r.json()
        except httpx.HTTPError:
            raise LookupFailed(f"I couldn't reach {service}. Is this computer online?") from None
        except ValueError:
            raise LookupFailed(f"{service} sent something I can't read. Try again in a few minutes.") from None
        if len(self._kept) > 200:
            self._kept.clear()
        self._kept[key] = (time.monotonic(), out)
        return out

    def place(self, name: str) -> dict:
        """Where a name is: a sizeable Indian town first, then one near home, then any Indian town, then the world."""
        name = RENAMED.get(name.lower(), name)
        got = self._get(
            GEO,
            {"name": name, "count": 10, "language": "en", "format": "json"},
            "the weather service",
            30 * 86400,
        ).get("results")
        towns = [p for p in got or [] if str(p.get("feature_code") or "PPL").startswith("PPL")]
        if not towns:
            raise LookupFailed(f"I can't find a place called {name.title()}. Try the nearest town.")
        same = [p for p in towns if self._plain(p["name"]) == self._plain(name)]
        near = [p for p in towns if p.get("country_code") == "IN"]
        for group in (
            [p for p in near if (p.get("population") or 0) >= 50_000],
            [p for p in near if p in same and p.get("admin1") == HOME_STATE],
            [p for p in same if (p.get("population") or 0) >= 500_000],  # Dubai, not the village in Uttar Pradesh
            [p for p in near if p in same and p.get("population")],
            same,
        ):
            if group:
                return group[0]
        return towns[0]

    @staticmethod
    def _plain(name: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if c.isalnum())

    def _name(self, p: dict) -> str:
        """With its state or country, so a wrong namesake shows. The usual city needs neither."""
        if p["name"] == self.city:
            return p["name"]
        extra = p.get("admin1") if p.get("country_code") == "IN" else p.get("country")
        return p["name"] + (f", {extra}" if extra and extra != p["name"] else "")

    def weather(self, ask: Ask, today: date) -> str:
        first = ask.day or today
        if not 0 <= (first - today).days < FORECAST_DAYS:
            return f"Forecasts only reach {FORECAST_DAYS} days ahead, so I can't say for {first:%a %d %b}."
        p = self.place(ask.what or self.city)
        d = self._get(
            FORECAST,
            {
                "latitude": p["latitude"],
                "longitude": p["longitude"],
                "timezone": "auto",
                "forecast_days": FORECAST_DAYS,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            },
            "the weather service",
            900,
        )
        try:
            days = {
                day: (code, hi, lo, wet)
                for day, code, hi, lo, wet in zip(
                    d["daily"]["time"],
                    d["daily"]["weather_code"],
                    d["daily"]["temperature_2m_max"],
                    d["daily"]["temperature_2m_min"],
                    d["daily"]["precipitation_probability_max"],
                    strict=True,
                )
            }
            now = d["current"]
            rows = []
            for i in range(ask.days):
                on = first + timedelta(days=i)
                got = days.get(on.isoformat())
                if got is None or got[1] is None or got[2] is None:
                    continue
                name = "today" if on == today else "tomorrow" if on == today + timedelta(days=1) else f"{on:%a %d %b}"
                rows.append(
                    (
                        name,
                        f"{SKY.get(got[0], 'mixed')}, {got[2]:.0f} to {got[1]:.0f}°C"
                        + (f", {got[3]:.0f}% chance of rain" if got[3] is not None else ""),
                        got[3],
                    )
                )
            here = (
                f"{now['temperature_2m']:.0f}°C and {SKY.get(now['weather_code'], 'mixed')}, feels like "
                f"{now['apparent_temperature']:.0f}°C"
            )
        except (KeyError, TypeError, ValueError):
            raise LookupFailed("The weather service sent something I can't read. Try again in a few minutes.") from None
        if not rows:
            raise LookupFailed(f"The weather service has no forecast for {first:%a %d %b}.")
        where = self._name(p)
        if ask.days > 1:
            return f"{where} (Open-Meteo):\n" + "\n".join(f"- {n}: {w}" for n, w, _ in rows)
        name, words, wet = rows[0]
        if ask.rain and wet is not None:
            words = (
                "Rain is likely" if wet >= 60 else "Rain is possible" if wet >= 30 else "Rain is unlikely"
            ) + f": {words}"
        lead = (
            f"{where} right now: {here}. Today: {words}."
            if first == today and not ask.rain
            else f"{where}, {name}: {words}."
        )
        return f"{lead} (Open-Meteo)"

    def air(self, ask: Ask, today: date) -> str:
        p = self.place(ask.what or self.city)
        d = self._get(
            AIR,
            {
                "latitude": p["latitude"],
                "longitude": p["longitude"],
                "timezone": "auto",
                "current": "us_aqi,pm2_5,pm10",
            },
            "the air quality service",
            900,
        )
        now = d.get("current") or {}
        aqi = now.get("us_aqi")
        if aqi is None:
            raise LookupFailed(f"There is no air reading for {self._name(p)} just now.")
        word = next(
            w
            for top, w in (
                (50, "good"),
                (100, "moderate"),
                (150, "unhealthy for sensitive groups"),
                (200, "unhealthy"),
                (300, "very unhealthy"),
                (10_000, "hazardous"),
            )
            if aqi <= top
        )
        dust = f", PM2.5 {now['pm2_5']:.0f} µg/m³" if now.get("pm2_5") is not None else ""
        return (
            f"Air in {self._name(p)} right now: {aqi:.0f} on the US scale, {word}{dust}. This is a model's estimate "
            "(Open-Meteo), and the official Indian index uses another scale."
            + (" I only have the air for now, not for later days." if ask.day and ask.day != today else "")
        )

    def news(self, topic: str, n: int = 5) -> str:
        edition = {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
        if topic:
            raw = self._get(f"{NEWS}/search", {"q": f"{topic} when:7d", **edition}, "the news service", 900, xml=True)
        else:
            raw = self._get(NEWS, edition, "the news service", 900, xml=True)
        if "<!ENTITY" in raw or "<!DOCTYPE" in raw:
            raise LookupFailed("The news service sent something I can't read.")
        try:
            items = ET.fromstring(raw).findall("./channel/item")  # noqa: S314 - entities refused above, size capped
        except ET.ParseError:
            raise LookupFailed("The news service sent something I can't read. Try again in a few minutes.") from None
        rows, seen = [], set()
        for it in items:
            title, source = (it.findtext("title") or "").strip(), (it.findtext("source") or "").strip()
            title = re.sub(r"<[^>]+>|\s+", " ", html.unescape(title)).strip()
            if source and title.endswith(f" - {source}"):
                title = title[: -len(source) - 3]
            if not title or title.lower() in seen:
                continue
            seen.add(title.lower())
            try:
                on = f", {parsedate_to_datetime(it.findtext('pubDate') or '').astimezone(IST):%d %b}"
            except (TypeError, ValueError):
                on = ""
            rows.append(f"- {title[:180]} ({source or 'source not named'}{on})")
            if len(rows) == n:
                break
        if not rows:
            return (
                f"No headlines about {topic} in the last 7 days (Google News)." if topic else "No headlines came back."
            )
        return (
            (f"Headlines about {topic}, last 7 days" if topic else "Top headlines")
            + " (Google News):\n"
            + "\n".join(rows)
        )

    def money(self, ask: Ask) -> str:
        if ask.frm == ask.to:
            return "That's the same currency."
        a, b = ask.frm.upper(), ask.to.upper()
        d = self._get(RATES, {"base": a, "symbols": b}, "the exchange rate service", 3600)
        try:
            rate, on = float(d["rates"][b]), date.fromisoformat(d["date"])
        except (KeyError, TypeError, ValueError):
            raise LookupFailed("The exchange rate service sent something I can't read.") from None
        got = ask.amount * rate
        amount = f"{ask.amount:,.2f}".removesuffix(".00")
        return (
            f"{amount} {a} is {got:,.2f} {b}"
            + (f" (1 {a} = {rate:,.4g} {b})" if ask.amount != 1 else "")
            + f", at the European Central Bank's rate of {on:%d %b}. A bank or card gives a little less."
        )

    def wiki(self, what: str) -> str | None:
        d = self._get(
            WIKI,
            {
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": what,
                "gsrlimit": 1,
                "prop": "extracts|info",
                "exintro": 1,
                "explaintext": 1,
                "exsentences": 3,
                "inprop": "url",
            },
            "Wikipedia",
            86400,
        )
        page = next(iter(((d.get("query") or {}).get("pages") or {}).values()), None)
        text = re.sub(r"\s+", " ", str((page or {}).get("extract") or "")).strip()
        if not text:
            return None
        link = f": {page['fullurl']}" if page.get("fullurl") else ""
        return f"{page.get('title', what)}: {text[:700]}\n(Wikipedia{link})"

    def answer(self, ask: Ask, today: date | None = None) -> str:
        today = today or datetime.now(IST).date()
        try:
            if ask.kind == "weather":
                return self.weather(ask, today)
            if ask.kind == "air":
                return self.air(ask, today)
            if ask.kind == "money":
                return self.money(ask)
            if ask.kind == "cricket":
                return "I have no live scores, only headlines.\n" + self.news("cricket India")
            if ask.kind == "news":
                return self.news(ask.what)
            return self.wiki(ask.what) or (
                f"Wikipedia has nothing on {ask.what}. I can't search the whole web; "
                f'"news about {ask.what}" looks through headlines.'
            )
        except LookupFailed as exc:
            return str(exc)
