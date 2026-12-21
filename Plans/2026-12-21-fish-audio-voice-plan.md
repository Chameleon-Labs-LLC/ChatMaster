# Fish Audio voice: research and plan (ops #53)

Status: plan only, nothing built. Needs Leland's choices (end of file).

## What ChatMaster has today

No voice at all: no text-to-speech, no speech-to-text, no voice-channel
code. `requirements.txt` installs plain `discord.py` (no `[voice]` extra, so
no PyNaCl), and the EC2 box has no FFmpeg requirement today.

## Fish Audio API (docs read 2026-12-21)

- TTS models: `s2.1-pro` is the API default; the models page recommends
  `s3-pro`. `s1` retires 2026-12-31. `drama-3` is the expressive one.
- Price: pay as you go, per million UTF-8 bytes of input text. `s2.1-pro`,
  `s2-pro`, `s3-pro`: $15. `drama-3`: $50. `s2.1-pro-free`: $0.
  A 1,500-character reply costs about 2 cents on `s2.1-pro`.
- Speech to text: `transcribe-2-pro` (files, `POST /v1/asr`) and
  `transcribe-stream-2` (realtime). The older ASR models were $0.36 an hour.
- Concurrency: 5 requests at once under $100 prepaid, 15 from $100, 50 from
  $1,000. A 429 has no `Retry-After`, so back off exponentially.
- REST: `POST https://api.fish.audio/v1/tts`, `Authorization: Bearer`,
  optional `model` header. Body: `text`, `reference_id` (voice model id),
  `format` (`mp3` default, `opus`, `wav`, `pcm`), `latency`
  (`low`/`normal`/`balanced`), `prosody.speed`, `prosody.volume`. The
  response streams in chunks.
- Live: `wss://api.fish.audio/v1/tts/live`, MessagePack events `start`,
  `text`…, `flush`, `stop`; the server sends `audio` chunks then `finish`.
- Voice cloning: `POST https://api.fish.audio/model` (multipart), 1 to 20
  clips, about 10 to 30 seconds of clear speech; private by default.
- Python SDK: `fish-audio-sdk` (1.x, `from fishaudio import AsyncFishAudio`,
  key from `FISH_API_KEY`). The old `fish_audio_sdk` package is frozen.
  It is async, so it fits the no-blocking rule.
- The pages read say nothing about consent for cloned voices. Check the
  terms of service before cloning anyone.

Sources: docs.fish.audio pricing-and-rate-limits, models-overview,
openapi-v1/text-to-speech, websocket/tts-live, sdk/python/overview,
model/create-model.

## Phases

1. **Spoken replies as files.** `/llm speak` (user) or a per-channel
   toggle (moderator) turns the bot's next reply, or a chosen reply via a
   message context menu "Read aloud", into an `opus`/`mp3` attachment. No
   voice channel, no PyNaCl, no FFmpeg. Text goes through `_sanitize()`,
   code blocks and PETSCII tiles are stripped first, and a byte cap per reply
   (for example 4,000) and a daily cap per server bound the cost. Usage is
   logged to `llm_usage` with `scope_id`, so `/llm cost` covers it.
   Voices: a short list of Fish Audio library voices per personality, set by
   an admin. About a day of work plus tests.
2. **Speaking in a voice channel.** `/voice join`, then replies to the text
   channel are also spoken in the voice channel. Needs `discord.py[voice]`
   (PyNaCl), FFmpeg on EC2 and the live WebSocket for low latency. Adds new
   commands against the 100-command cap.
3. **Listening.** Voice receive is not in discord.py; it needs an extension
   (such as `discord-ext-voice-recv`) plus `transcribe-stream-2`. This is
   where the #81 "reflex/cortex" idea and OpenAI Realtime would be compared.
   Recording people in a voice channel needs a clear notice and opt-in.

Cloned voices (any phase): admin only, private models, and only from audio
the speaker gave with consent. Never clone a voice from a user's upload on
request.

## Choices for Leland

1. Build phase 1 now, or wait for a voice-channel design?
2. Who may turn speech on: users per reply, moderators per channel, or both?
3. Spend caps: bytes per reply and per server per day.
4. Allow cloned voices at all, and if so who supplies the audio?
5. A Fish Audio API key in `.env` as `FISH_API_KEY` (prod needs it set).
