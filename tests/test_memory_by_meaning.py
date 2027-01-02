"""Memory by meaning (ADR-0030): records are embedded through the router, kept in the server's own database, found
by meaning as well as by words, never sent to a cloud route when they are about sessions or participants, and
erased with the participant."""
import json
import os
import re
import sqlite3
import tempfile
import unittest

import httpx

from app.channels.model import InboundMessage
from app.config import Settings
from app.core.facts import Fact, Sensitivity, Status
from app.pa.recall import memory_items, search
from app.router.adapters import (PROVIDERS, ProviderError, build_router, embed_model, local_ollama,
                                 openai_compatible)
from app.router.policy import Priority, QueueTicket, Router, default_routes
from app.wiring import build_org
from app.wiring_erasure import Erasure
from tests.test_e2e_loop import ENV, FakeSender

CHILD = "Riya Sharma"

# A tiny "model" for tests: words that mean the same thing share an axis, so a paraphrase lands close by.
CONCEPTS = {
    "money": {"money", "fund", "funds", "funding", "sponsor", "sponsors", "sponsorship", "donation", "cash", "giving",
              "pay", "paying"},
    "kit": {"kit", "kits", "equipment", "tools", "hardware"},
    "robot": {"robot", "robots", "robotics"},
    "post": {"post", "posts", "instagram", "reel"},
    "day": {"friday", "monday", "weekly", "every"},
}
AXES = list(CONCEPTS)


def embed(text):
    v = [0.0] * (len(AXES) + 1)
    for w in re.findall(r"[a-z]+", text.lower()):
        for i, axis in enumerate(AXES):
            if w in CONCEPTS[axis]:
                v[i] += 1.0
                break
        else:
            v[-1] += 0.1
    return v


class FakeEmbedder:
    """Stands in for one provider's embedding endpoint: keeps what it was sent."""

    def __init__(self, model):
        self.model, self.sent, self.fail, self.during = model, [], False, None

    def __call__(self, route, payload):
        if "embed" not in payload:
            raise ProviderError("chat is not part of this test")
        self.sent.append((route.name, list(payload["embed"])))
        if self.during:
            self.during()
        if self.fail:
            raise ProviderError("down")
        return {"model": self.model, "vectors": [embed(t) for t in payload["embed"]]}

    def texts(self):
        return [t for _, batch in self.sent for t in batch]


def embed_router(local_up=True, cloud_up=True):
    routes = default_routes()
    for r in routes:
        if r.name == "core-cpu":
            r.available = local_up
        if r.name == "cf-small":
            r.available = cloud_up
    cloud, local = FakeEmbedder("fake-cloud"), FakeEmbedder("fake-local")
    router = Router(routes, {"cloudflare": cloud, "core_cpu": local})
    router.embed_models = {"cf-small": "fake-cloud", "core-cpu": "fake-local", "pc-worker": "fake-local"}
    return router, cloud, local


def build(db=None, router=None, env=None):
    db = db or os.path.join(tempfile.mkdtemp(), "a.db")
    org = build_org(Settings(), env=dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=db, **(env or {})),
                    senders={"telegram": FakeSender()})
    org.router = router
    return org, db


def fact(org, value, kind="partnership", subject="org:acme", sensitivity=Sensitivity.INTERNAL):
    return org.facts.add(Fact(subject=subject, kind=kind, value=value, source="chat:dhruva", writer="dhruva",
                              status=Status.VERIFIED, sensitivity=sensitivity))


def say(org, text, chat="100"):
    return org.dispatcher.handle(InboundMessage("telegram", chat, text=text))


def vector_rows(db):
    with sqlite3.connect(db) as c:
        return {item: model for item, model in c.execute("SELECT item, model FROM memory_vectors")}


class EmbeddingAdapters(unittest.TestCase):
    """The request and response shapes of the two embedding endpoints, with fake HTTP."""

    def route(self, name):
        return next(r for r in default_routes() if r.name == name)

    def test_cloudflare_workers_ai_embeddings(self):
        seen = []

        def handler(request):
            seen.append(request)
            texts = json.loads(request.content)["text"]
            return httpx.Response(200, json={"result": {"shape": [len(texts), 3],
                                                        "data": [[0.1, 0.2, 0.3] for _ in texts]}, "success": True})
        env = {"CLOUDFLARE_API_TOKEN": "t", "CLOUDFLARE_ACCOUNT_ID": "acc"}
        call = openai_compatible(PROVIDERS["cloudflare"], client=httpx.Client(transport=httpx.MockTransport(handler)),
                                 env=env)
        out = call(self.route("cf-small"), {"embed": ["posts on  Friday", "sponsors"]})
        self.assertEqual(out, {"model": "@cf/baai/bge-base-en-v1.5", "vectors": [[0.1, 0.2, 0.3]] * 2})
        req = seen[0]
        self.assertEqual(req.url.path, "/client/v4/accounts/acc/ai/run/@cf/baai/bge-base-en-v1.5")
        self.assertEqual(req.headers["authorization"], "Bearer t")
        self.assertEqual(json.loads(req.content), {"text": ["posts on Friday", "sponsors"]})
        call(self.route("cf-small"), {"embed": ["who pays"], "task": "query"})
        self.assertTrue(json.loads(seen[1].content)["text"][0].startswith("Represent this sentence"))

    def test_ollama_embeddings_on_our_own_machine(self):
        seen = []

        def handler(request):
            seen.append(request)
            body = json.loads(request.content)
            data = [{"object": "embedding", "index": i, "embedding": [float(i), 1.0]}
                    for i in range(len(body["input"]))]
            return httpx.Response(200, json={"object": "list", "data": list(reversed(data)), "model": body["model"]})
        env = {"CORE_CPU_URL": "http://127.0.0.1:11434/v1"}
        call = local_ollama("core_cpu", client=httpx.Client(transport=httpx.MockTransport(handler)), env=env)
        out = call(self.route("core-cpu"), {"embed": ["a", "b"], "task": "document"})
        self.assertEqual(out, {"model": "nomic-embed-text", "vectors": [[0.0, 1.0], [1.0, 1.0]]})   # by index
        self.assertEqual(str(seen[0].url), "http://127.0.0.1:11434/v1/embeddings")
        self.assertEqual(json.loads(seen[0].content), {"model": "nomic-embed-text",
                                                      "input": ["search_document: a", "search_document: b"]})
        env["EMBED_MODEL_CORE_CPU"] = "mxbai-embed-large"
        self.assertEqual(call(self.route("core-cpu"), {"embed": ["a"]})["model"], "mxbai-embed-large")
        self.assertEqual(embed_model(self.route("pc-worker"), {}), "nomic-embed-text")

    def test_bad_answers_and_refusals_are_provider_errors(self):
        def wrong_count(request):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})
        env = {"CORE_CPU_URL": "http://127.0.0.1:11434/v1"}
        call = local_ollama("core_cpu", client=httpx.Client(transport=httpx.MockTransport(wrong_count)), env=env)
        with self.assertRaises(ProviderError):
            call(self.route("core-cpu"), {"embed": ["a", "b"]})
        with self.assertRaises(ProviderError):
            call(self.route("core-cpu"), {"embed": []})

        def busy(request):
            return httpx.Response(429, headers={"retry-after": "30"})
        cf = openai_compatible(PROVIDERS["cloudflare"], client=httpx.Client(transport=httpx.MockTransport(busy)),
                               env={"CLOUDFLARE_API_TOKEN": "t", "CLOUDFLARE_ACCOUNT_ID": "acc"})
        with self.assertRaises(ProviderError) as got:
            cf(self.route("cf-small"), {"embed": ["a"]})
        self.assertEqual(got.exception.retry_after, 30.0)
        public = local_ollama("core_cpu", client=httpx.Client(transport=httpx.MockTransport(wrong_count)),
                              env={"CORE_CPU_URL": "http://8.8.8.8:11434/v1"})
        with self.assertRaises(ProviderError):
            public(self.route("core-cpu"), {"embed": ["a"]})

    def test_the_production_router_knows_each_routes_embedding_model(self):
        env = {"CLOUDFLARE_API_TOKEN": "t", "CLOUDFLARE_ACCOUNT_ID": "acc", "CORE_CPU_URL": "http://127.0.0.1:1/v1",
               "EMBED_MODEL_CF_SMALL": "@cf/baai/bge-small-en-v1.5"}
        router = build_router(Settings(), env=env, claude_lane_active=False)
        self.assertEqual(router.embed_models, {"cf-small": "@cf/baai/bge-small-en-v1.5",
                                               "core-cpu": "nomic-embed-text", "pc-worker": "nomic-embed-text"})
        self.assertEqual([r.name for r in router.candidates("embed", Sensitivity.INTERNAL, Priority.BATCH)],
                         ["core-cpu", "cf-small"])                # local first
        self.assertEqual([r.name for r in router.candidates("embed", Sensitivity.PARTICIPANT, Priority.BATCH)],
                         ["core-cpu"])


class DataClassRouting(unittest.TestCase):
    def test_participant_text_never_goes_to_cloudflare(self):
        router, cloud, local = embed_router(local_up=False)
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        fact(org, f"{CHILD} built the best robot today", kind="founder_note", subject="activity:a1")
        fact(org, "the robotics club photos look great", kind="decision", subject="org:anantam")
        org.semantic.sync(org.router, lambda: memory_items(org))
        self.assertTrue(cloud.texts())
        self.assertFalse(any(CHILD in t or "photos" in t for t in cloud.texts()))
        self.assertEqual(local.sent, [])
        status = org.semantic.status(org.router, memory_items(org))
        self.assertEqual(status["waiting"]["no_route"], 2)          # found by words only, for now
        self.assertIn("by their words only", say(org, "memory status"))
        # A direct call is refused by the router itself, whatever asks.
        self.assertIsInstance(router.call("embed", Sensitivity.PARTICIPANT, {"embed": [CHILD]}), QueueTicket)
        self.assertFalse(any(CHILD in t for t in cloud.texts()))

    def test_a_question_about_participants_is_embedded_locally_or_not_at_all(self):
        router, cloud, local = embed_router(local_up=False)
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        org.semantic.sync(org.router, lambda: memory_items(org))
        before = len(cloud.texts())
        search(org, "dhruva", "which photos did the guardians sign for")
        self.assertEqual(len(cloud.texts()), before)
        search(org, "dhruva", "who is giving us money")
        self.assertEqual(len(cloud.texts()), before + 1)

    def test_when_the_local_model_is_back_it_takes_everything(self):
        router, cloud, local = embed_router(local_up=False)
        org, db = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        fact(org, f"{CHILD} built the best robot today", kind="founder_note", subject="activity:a1")
        org.semantic.sync(org.router, lambda: memory_items(org))
        router.routes["core-cpu"].available = True
        org.semantic.sync(org.router, lambda: memory_items(org))
        self.assertTrue(any(CHILD in t for t in local.texts()))
        self.assertEqual(set(vector_rows(db).values()), {"fake-local"})   # the cloud vector was made again locally
        self.assertFalse(any(CHILD in t for t in cloud.texts()))


class Indexing(unittest.TestCase):
    def setUp(self):
        self.router, self.cloud, self.local = embed_router()
        self.org, self.db = build(router=self.router)

    def sync(self):
        return self.org.semantic.sync(self.org.router, lambda: memory_items(self.org))

    def test_only_new_or_changed_records_are_embedded(self):
        f = fact(self.org, "Acme agreed to sponsor our robotics kits")
        fact(self.org, "posts go out every Friday", kind="decision", subject="org:anantam")
        self.assertEqual(self.sync()["indexed"], 2)
        self.assertEqual(len(self.local.texts()), 2)
        self.assertEqual(self.sync(), {"indexed": 0, "removed": 0, "waiting": 0})
        self.assertEqual(len(self.local.texts()), 2)                 # nothing changed: nothing sent
        new = self.org.facts.correct(f.id, "Acme agreed to fund our robotics kits", by="dhruva")
        got = self.sync()
        self.assertEqual((got["indexed"], got["removed"]), (1, 1))
        self.assertIn(f"fact:{new.id}", vector_rows(self.db))
        self.assertNotIn(f"fact:{f.id}", vector_rows(self.db))

    def test_work_per_tick_is_capped(self):
        self.org.semantic.per_tick = 5
        for i in range(12):
            fact(self.org, f"lead number {i} likes robotics", subject=f"org:lead{i}")
        got = self.sync()
        self.assertEqual(got["indexed"], 5)
        self.assertGreaterEqual(got["waiting"], 7)

    def test_a_model_change_embeds_everything_again(self):
        fact(self.org, "Acme agreed to sponsor our robotics kits")
        self.sync()
        self.router.embed_models["core-cpu"] = self.local.model = "fake-local-2"
        status = self.org.semantic.status(self.router, memory_items(self.org))
        self.assertEqual(status["waiting"]["model"], 1)
        self.sync()
        self.assertEqual(set(vector_rows(self.db).values()), {"fake-local-2"})

    def test_a_failed_call_rests_and_nothing_is_stored(self):
        fact(self.org, "Acme agreed to sponsor our robotics kits")
        self.local.fail = self.cloud.fail = True
        self.assertEqual(self.sync()["indexed"], 0)
        self.assertEqual(vector_rows(self.db), {})
        sent = len(self.local.sent) + len(self.cloud.sent)
        self.local.fail = self.cloud.fail = False
        self.sync()                                                   # still resting: no new call yet
        self.assertEqual(len(self.local.sent) + len(self.cloud.sent), sent)

    def test_an_erasure_during_the_wait_drops_the_answer(self):
        fact(self.org, f"{CHILD} came to the robotics club")
        self.local.during = lambda: self.org.semantic.erase(set())
        self.sync()
        self.assertEqual(vector_rows(self.db), {})

    def test_vectors_survive_a_restart(self):
        fact(self.org, "Acme agreed to sponsor our robotics kits")
        self.sync()
        router, _, local = embed_router()
        again, _ = build(db=self.db, router=router)
        self.assertEqual(set(again.semantic.rows), set(vector_rows(self.db)))
        again.semantic.sync(router, lambda: memory_items(again))
        self.assertEqual(local.texts(), [])                           # nothing embedded twice
        found = search(again, "dhruva", "who is giving us money for equipment")
        self.assertIn("Acme", found[0].text)

    def test_the_scheduler_runs_it(self):
        self.assertIn("memory_index", [j.name for j in self.org.scheduler.jobs])
        fact(self.org, "Acme agreed to sponsor our robotics kits")
        from datetime import datetime, timezone
        self.org.scheduler.tick(datetime.now(timezone.utc))
        self.assertTrue(vector_rows(self.db))

    def test_memory_status_is_for_the_founder(self):
        fact(self.org, "Acme agreed to sponsor our robotics kits")
        self.sync()
        said = say(self.org, "memory status")
        self.assertIn("1 of 1 record(s) searchable by meaning", said)
        self.assertIn("fake-local (core-cpu)", said)
        self.assertIn("Everything is indexed", said)
        self.assertIn("Only the founder", say(self.org, "memory status", chat="300"))


class HybridRecall(unittest.TestCase):
    QUESTION = "who is giving us money for equipment"

    def test_a_paraphrase_the_words_miss_is_found_by_meaning(self):
        router, _, _ = embed_router()
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        fact(org, "posts go out every Friday", kind="decision", subject="org:anantam")
        self.assertEqual(search(org, "dhruva", self.QUESTION), [])           # no word in common
        org.semantic.sync(org.router, lambda: memory_items(org))
        found = search(org, "dhruva", self.QUESTION)
        self.assertEqual(len(found), 1)
        self.assertIn("Acme agreed to sponsor", found[0].text)
        self.assertEqual(found[0].kind, "partnership")
        # Words still count: an exact mention ranks with the meaning.
        both = search(org, "dhruva", "Friday posts")
        self.assertIn("Friday", both[0].text)

    def test_without_any_route_recall_is_words_only(self):
        router, cloud, local = embed_router(local_up=False, cloud_up=False)
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        org.semantic.sync(org.router, lambda: memory_items(org))
        self.assertEqual(cloud.sent + local.sent, [])
        self.assertEqual(router.queue, [])                            # nothing was even tried
        self.assertEqual(search(org, "dhruva", self.QUESTION), [])
        self.assertIn("Acme", search(org, "dhruva", "Acme sponsor")[0].text)

    def test_a_failing_question_embedding_falls_back_to_words(self):
        router, _, local = embed_router(cloud_up=False)
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        org.semantic.sync(org.router, lambda: memory_items(org))
        local.fail = True
        self.assertIn("Acme", search(org, "dhruva", "Acme robotics")[0].text)
        self.assertEqual(search(org, "dhruva", self.QUESTION), [])

    def test_the_context_slice_gets_it_too(self):
        from app.wiring_brain import context_for
        router, _, _ = embed_router()
        org, _ = build(router=router)
        fact(org, "Acme agreed to sponsor our robotics kits")
        org.semantic.sync(org.router, lambda: memory_items(org))
        _, records = context_for(org, "dhruva", self.QUESTION)
        self.assertIn("Acme agreed to sponsor", records)

    def test_switched_off(self):
        org, _ = build(router=embed_router()[0], env={"MEMORY_BY_MEANING": "0"})
        self.assertIsNone(org.semantic)
        fact(org, "Acme agreed to sponsor our robotics kits")
        self.assertEqual(search(org, "dhruva", self.QUESTION), [])

    def test_a_router_without_the_capability_is_left_alone(self):
        class Plain:                           # e.g. the conversation tests' stand-in router
            def call(self, *a, **k):
                raise AssertionError("no call expected")

            def __getattr__(self, name):
                return lambda *a, **k: None
        org, _ = build(router=Plain())
        fact(org, "Acme agreed to sponsor our robotics kits")
        self.assertEqual(org.semantic.sync(org.router, lambda: memory_items(org))["indexed"], 0)
        self.assertIn("Acme", search(org, "dhruva", "Acme")[0].text)


class ErasureTakesTheVectors(unittest.TestCase):
    def test_erasing_a_participant_deletes_their_vectors(self):
        router, cloud, local = embed_router()
        org, db = build(router=router)
        named = fact(org, f"{CHILD} won the robotics prize", kind="decision", subject="org:anantam")
        other = fact(org, "Acme agreed to sponsor our robotics kits")
        org.conversation.summaries["dhruva"] = f"- They said: {CHILD} loved the robot; I replied: lovely"
        org.semantic.sync(org.router, lambda: memory_items(org))
        self.assertIn(f"fact:{named.id}", vector_rows(db))
        self.assertIn("chat:dhruva", vector_rows(db))
        got = Erasure(org, CHILD, "guardian withdrew").run("dhruva")
        self.assertEqual(got["vectors"], 2)
        rows = vector_rows(db)
        self.assertNotIn(f"fact:{named.id}", rows)
        self.assertNotIn("chat:dhruva", rows)
        self.assertIn(f"fact:{other.id}", rows)
        sent = len(local.texts()) + len(cloud.texts())
        org.semantic.sync(org.router, lambda: memory_items(org))          # the cleaned summary is embedded again
        later = (local.texts() + cloud.texts())[sent:]
        self.assertTrue(later)
        self.assertFalse(any(CHILD in t for t in later))
        self.assertIn("chat:dhruva", vector_rows(db))


if __name__ == "__main__":
    unittest.main()
