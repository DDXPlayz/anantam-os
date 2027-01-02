# ADR-0030: Memory by meaning

Date: 2026-12-28. Status: proposed (built on branch `claude/grow-memory`; the founder reviews in the pull request).
Builds on ADR-0019 (recall), ADR-0027 (erasure) and ADR-0029 (conversation memory).

## Context

The founder wants Arthur's memory to grow as the data changes. Recall (`app/pa/recall.py`) found records only by
the words they share with the question, scanning every record each time: "who is giving us money for equipment"
missed "Acme agreed to sponsor our robotics kits". The router already listed an `embed` capability on Cloudflare
(`cf-small`) and the server's Ollama (`core-cpu`), but nothing implemented or used it.

## Decision

1. **Embedding through the router.** `{"embed": [texts], "task": "query" | "document"}` returns
   `{"model", "vectors"}`. Cloudflare Workers AI uses its own `/ai/run/<model>` (default `@cf/baai/bge-base-en-v1.5`);
   the local routes use Ollama's OpenAI-compatible `/v1/embeddings` (default `nomic-embed-text`, on `core-cpu` and
   now also `pc-worker`). Models are set with `EMBED_MODEL_<ROUTE>`; query and document prefixes follow each model
   card. Local routes rank first for `embed`, so the index normally lives in one local model. No paid route, no key
   in code; the paid API still has no adapter.
2. **Data classes hold.** Each record is embedded with its own class. Session reports (`founder_note`,
   `participant_count`, anything on an `activity:` subject) and any text with the conversation module's sensitive
   words are treated as participant data: only local routes may embed them (the router's hard rule). With no allowed
   route the record stays keyword-only and "memory status" says so. A question with sensitive words is embedded
   locally too.
3. **The index** (`app/pa/semantic.py`) is a mutable table `memory_vectors` in the existing SQLite journal: item id
   (`fact:<id>`, `partner:`, `lead:`, `opportunity:`, `work:`, `chat:<person>`), kind, source, data class, model,
   route, dimension, float32 vector, a hash of the embedded text, and when. It never stores the text. It loads at
   start-up, so vectors survive a restart. Recall's record list (`records()`) is the one source for both searching
   and indexing, so everything recall can show is indexed: facts (decisions, preferences, meeting notes, track record,
   session reports, critic notes, strategy, outcomes), partners, leads, opportunities, finished work and goal steps,
   and each person's conversation summary (shown only to that person).
4. **Incremental, off the reply path.** A scheduler job (`memory_index`, every two minutes) drops vectors of records
   that are gone, then embeds at most `MEMORY_INDEX_PER_TICK` (32) new or changed records in batches of 16. The router
   steps aside while it waits (ADR-0023); afterwards only records whose text is unchanged are stored, and an erasure
   during the wait drops the whole answer. A failed call rests that data class for ten minutes. Records are embedded
   again when the route that made them now has another model, when their model is no longer configured, or when a
   cloud route made them and a local one is back. A question is compared only with vectors of the model that
   embedded it.
5. **Hybrid recall.** `search()` keeps its signature and `Found` shape. With vectors, keyword matches (the old
   threshold) and meaning matches (cosine at or above the model's floor and within 0.12 of the best) are fused by
   reciprocal rank. Without vectors, or when the question's embedding fails or times out (5 s), it is exactly the old
   keyword search. The context slice (`wiring_brain.context_for`), research answers and lookups benefit unchanged.
6. **Erasure.** Erasing a participant deletes, before anything else changes, the vectors of every record whose text
   names them and of every erased fact, clears the in-memory question cache, and counts them (`vectors`). The table
   uses SQLite's `secure_delete`, so the bytes are overwritten. Cleaned records are embedded again later.
7. **"memory status"** (founder only): records searchable by meaning, by model and route, and what waits (new,
   changed, after a model change, or with no allowed route). `MEMORY_BY_MEANING=0` switches the feature off.

## Consequences

- Without `CORE_CPU_URL` and an embedding model pulled in Ollama, session and participant records stay keyword-only.
  Internal records may be embedded by Cloudflare when its key is set and the local model is down.
- Similarity floors per model (`bge` 0.7, `nomic` 0.55) are estimates from the models' usual score ranges, not
  measured on Anantam's records; `MEMORY_MIN_SIMILARITY` overrides them. Tune after a week of real use.
- A linear cosine scan with numpy is enough for tens of thousands of records; a dedicated vector store can replace
  the table later without changing callers.
- The PostgreSQL schema in `db/migrations` doesn't have this table yet (it doesn't have `records` either).
- Departments' standing context (`org_context`, `pitch_context`) is not per-question and doesn't use recall yet.
