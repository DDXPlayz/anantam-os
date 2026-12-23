# A local model that looks at photos (23 Dec 2026)

Need: say what is in a photo (kind, short description, tags) without the photo leaving the founder's PC.

- Choice: `qwen3-vl:4b` in Ollama. Apache 2.0, about 3.3 GB to download (2.5 GB model, 839 MB vision part), needs Ollama
  0.12.7 or newer. Source: https://ollama.com/library/qwen3-vl:4b
- It answers on Ollama's OpenAI-shaped `/v1/chat/completions`, the same address as `WORKER_URL`.
- A larger sibling (8B) exists if the PC has memory to spare: set `MODEL_PC_VISION`.
- The score, date, blur and duplicate checks do not use it. Without it, photos are still sorted, only not described.
- Not verified on the PC yet: speed, quality on real event photos, and memory with the voice models also running.
