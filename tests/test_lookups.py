"""Weather, air, headlines, exchange rates and Wikipedia, against recorded shapes of each service (ADR-0024)."""

import unittest
from datetime import date, datetime, timedelta

import httpx

from app.pa.lookups import IST, Ask, Lookups, understand
from tests.test_reliability import Org, mock_http

FRI = date(2026, 12, 25)
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>Students build a robot &amp; win - The Example Times</title><link>https://e.org/1</link>
<pubDate>Thu, 24 Dec 2026 20:00:00 GMT</pubDate><source url="https://e.org">The Example Times</source></item>
<item><title>Students build a robot &amp; win - The Example Times</title><source>The Example Times</source></item>
<item><title>Second story</title><source>Other</source></item></channel></rss>"""


class Services:
    """Stands in for all five services and notes what was asked of them."""

    def __init__(self, today=FRI):
        self.today, self.asked, self.down = today, [], False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        q = dict(r.url.params)
        self.asked.append((r.url.host, q))
        if self.down:
            raise httpx.ConnectError("no network")
        if r.url.host.startswith("geocoding"):
            towns = {
                "salem": [
                    {
                        "name": "Salem",
                        "country_code": "US",
                        "country": "United States",
                        "population": 170000,
                        "latitude": 44.9,
                        "longitude": -123,
                    },
                    {
                        "name": "Salem",
                        "country_code": "IN",
                        "country": "India",
                        "population": 800000,
                        "latitude": 11.6,
                        "longitude": 78.1,
                    },
                ],
                "paris": [
                    {
                        "name": "Paris",
                        "country_code": "FR",
                        "country": "France",
                        "population": 2100000,
                        "latitude": 48.8,
                        "longitude": 2.3,
                    }
                ],
                "atlantis": [],
            }
            default = [
                {
                    "name": q["name"],
                    "country_code": "IN",
                    "country": "India",
                    "population": 500000,
                    "latitude": 28.6,
                    "longitude": 77.2,
                }
            ]
            return httpx.Response(200, json={"results": towns.get(q["name"].lower(), default)})
        if r.url.host == "api.open-meteo.com":
            days = [(self.today + timedelta(days=i)).isoformat() for i in range(16)]
            return httpx.Response(
                200,
                json={
                    "current": {
                        "temperature_2m": 14.2,
                        "apparent_temperature": 12.6,
                        "relative_humidity_2m": 80,
                        "weather_code": 45,
                    },
                    "daily": {
                        "time": days,
                        "weather_code": [45, 63] + [0] * 14,
                        "temperature_2m_max": [19.6] * 16,
                        "temperature_2m_min": [7.4] * 15 + [None],
                        "precipitation_probability_max": [2, 80] + [0] * 14,
                    },
                },
            )
        if r.url.host.startswith("air"):
            return httpx.Response(200, json={"current": {"us_aqi": 212, "pm2_5": 140.4, "pm10": 220}})
        if r.url.host == "news.google.com":
            return httpx.Response(200, text=RSS)
        if r.url.host == "api.frankfurter.dev":
            return httpx.Response(
                200, json={"amount": 1.0, "base": q["base"], "date": "2026-12-24", "rates": {q["symbols"]: 90.5}}
            )
        if q.get("gsrsearch") == "xyzzyq":
            return httpx.Response(200, json={"batchcomplete": ""})
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "title": "Photosynthesis",
                            "extract": "Photosynthesis is how plants make food.",
                            "fullurl": "https://en.wikipedia.org/wiki/Photosynthesis",
                        }
                    }
                }
            },
        )


class Understanding(unittest.TestCase):
    def test_questions(self):
        sat = FRI + timedelta(days=1)
        for text, want in {
            "What's the weather?": ("weather", "", None, 1),
            "weather in Noida tomorrow": ("weather", "noida", sat, 1),
            "will it rain on Saturday in Gurgaon": ("weather", "gurgaon", sat, 1),
            "how's the weather in Mumbai this weekend": ("weather", "mumbai", sat, 2),
            "kal delhi ka mausam": ("weather", "delhi", sat, 1),
            "kal barish hogi kya": ("weather", "", sat, 1),
            "will it rain at the workshop tomorrow": ("weather", "", sat, 1),
            "weather on friday": ("weather", "", FRI, 1),
            "what's the aqi in Noida": ("air", "noida", None, 1),
            "headlines": ("news", "", None, 1),
            "get me the news on ISRO": ("news", "isro", None, 1),
            "look up photosynthesis": ("wiki", "photosynthesis", None, 1),
        }.items():
            a = understand(text, FRI)
            self.assertIsNotNone(a, text)
            self.assertEqual((a.kind, a.what, a.day, a.days), want, text)

    def test_money(self):
        for text, want in {
            "500 dollars in rupees": (500, "usd", "inr"),
            "usd to inr": (1, "usd", "inr"),
            "convert 2 lakh rupees to dollars": (200_000, "inr", "usd"),
            "euro rate today": (1, "eur", "inr"),
            "how much is $1,500 in inr": (1500, "usd", "inr"),
        }.items():
            a = understand(text, FRI)
            self.assertIsNotNone(a, text)
            self.assertEqual((a.amount, a.frm, a.to), want, text)

    def test_work_and_thinking_aloud_are_not_lookups(self):
        for text in (
            "make a post about the weather station",
            "what did we decide about the weather balloon",
            "weather station workshop done with 30 kids",
            "find us press coverage",
            "any news about our leads",
            "any news",
            "good news",
            "share the news about the workshop",
            "search for sponsors",
            "rain",
            "15% of 2000",
            "session at Noida on friday",
            "what do I have tomorrow",
            "add buy dollars to my list",
            "find schools in Delhi",
            "press news",
        ):
            self.assertIsNone(understand(text, FRI), text)


class Answers(unittest.TestCase):
    def setUp(self):
        self.web = Services()
        self.look = Lookups(mock_http(self.web), city="New Delhi")

    def ask(self, text):
        return self.look.answer(understand(text, FRI), FRI)

    def test_weather(self):
        self.assertIn(
            "New Delhi right now: 14°C and fog, feels like 13°C. Today: fog, 7 to 20°C, 2% chance of rain",
            self.ask("weather"),
        )
        self.assertIn("Rain is likely: rain", self.ask("will it rain tomorrow"))
        self.assertEqual(self.ask("weather this weekend").count("\n- "), 2)
        self.assertIn("Paris, France", self.ask("weather in Paris"))
        self.assertIn("only reach 16 days", self.ask("weather on 5 Mar"))
        self.assertIn("no forecast", self.ask("weather on 9 Jan"))  # the day is there but empty
        self.assertIn("can't find a place", self.ask("weather in Atlantis"))

    def test_the_indian_town_wins_over_its_namesake(self):
        self.ask("weather in Salem")
        self.assertEqual(self.web.asked[-1][1]["latitude"], "11.6")

    def test_places_as_the_real_index_answers_them(self):
        """Seen live on 25 Dec: old city names led to Pakistan, Leh to Le Havre, Dwarka to Gujarat."""

        def town(name, state, code="IN", people=None, kind="PPL"):
            return {
                "name": name, "admin1": state, "country_code": code, "country": code, "population": people,
                "feature_code": kind, "latitude": 1, "longitude": 1,
            }  # fmt: skip

        index = {
            "Bengaluru": [town("Bengaluru", "Karnataka", people=8495492)],
            "Bangalore": [town("Bangalore Town", "Sindh", "PK")],
            "leh": [town("Le Havre", "Normandy", "FR", 185972), town("Leh", "Ladakh", people=37475)],
            "dwarka": [
                town("Dw\u0101rka", "Gujarat", people=38873),
                town("Dwarka", "National Capital Territory of Delhi"),
            ],
            "dubai": [town("Dubai", "Uttar Pradesh", people=2139), town("Dubai", "Dubai", "AE", 3790000)],
            "hosur": [town("Hosur Airport", "Tamil Nadu", kind="AIRP"), town("Hosur", "Tamil Nadu", people=245354)],
        }
        look = Lookups(mock_http(lambda r: httpx.Response(200, json={"results": index[r.url.params["name"]]})))
        for asked, want in {
            "Bangalore": "Karnataka",
            "leh": "Ladakh",
            "dwarka": "National Capital Territory of Delhi",
            "dubai": "Dubai",
            "hosur": "Tamil Nadu",
        }.items():
            self.assertEqual(look.place(asked)["admin1"], want, asked)
            self.assertNotIn("Airport", look.place(asked)["name"])

    def test_air_news_money_wiki(self):
        self.assertIn("212 on the US scale, very unhealthy", self.ask("aqi"))
        news = self.ask("news about robotics")
        self.assertIn("- Students build a robot & win (The Example Times, 25 Dec)", news)
        self.assertEqual(news.count("Students build"), 1)
        self.assertIn("500 USD is 45,250.00 INR", self.ask("500 dollars in rupees"))
        self.assertIn("plants make food", self.ask("look up photosynthesis"))
        self.assertIn("Wikipedia has nothing", self.ask("look up xyzzyq"))
        self.assertIn("no live scores", self.ask("cricket score"))

    def test_same_question_twice_asks_once(self):
        self.ask("weather")
        n = len(self.web.asked)
        self.ask("weather")
        self.assertEqual(len(self.web.asked), n)

    def test_faults_are_said_plainly(self):
        self.web.down = True
        for text in ("weather", "headlines", "usd to inr", "aqi", "look up photosynthesis"):
            self.assertIn("couldn't reach", self.ask(text), text)
        for reply in (
            httpx.Response(500),
            httpx.Response(200, text="<html>"),
            httpx.Response(200, json={}),
            httpx.Response(200, text="<!DOCTYPE x [<!ENTITY a 'b'>]><rss/>"),
        ):
            look = Lookups(mock_http(lambda r, reply=reply: reply))
            for kind in ("weather", "air", "news", "money", "wiki"):
                self.assertTrue(look.answer(Ask(kind, "x", frm="usd", to="inr"), FRI))


class InChat(Org):
    def setUp(self):
        super().setUp()
        self.web = Services(datetime.now(IST).date())
        self.org.lookups.http = mock_http(self.web)

    def test_only_the_question_leaves(self):
        self.assertIn("New Delhi right now", self.say(self.org, "Arthur, what's the weather?"))
        self.say(self.org, "news about robotics")
        sent = " ".join(str(q) for _, q in self.web.asked)
        self.assertNotIn("dhruva", sent.lower())
        self.assertNotIn("robotics", str([a for a in self.org.audit.entries() if a.action == "lookup"]))

    def test_someone_we_know_is_answered_from_our_records(self):
        self.say(self.org, "lead: Acme Trust | hi@acme.example | csr | Funds labs | Asha")
        self.assertIn("From our own records", self.say(self.org, "look up Acme Trust"))
        self.assertFalse(self.web.asked)

    def test_switched_off(self):
        self.env["LIVE_LOOKUPS"] = "0"
        self.assertIn("switched off", self.say(self.build(), "what's the weather"))


if __name__ == "__main__":
    unittest.main()
