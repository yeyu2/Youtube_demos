# Gemini 4 Live API + LiveKit Voice Benchmark & Demos

Runnable Python demos for testing **Gemini 4 Live** (`gemini-4-live`), **Gemini 4 Live Translate** (`gemini-4-live-translate`), and **LiveKit Agents** (`livekit-agents >= 1.9.1`).

## Scripts

| File | What it tests |
| :--- | :--- |
| `00_live_roundtrip.py` | Plays a spoken audio sample while streaming 16kHz PCM chunks to Gemini 4 Live, runs a live millisecond stopwatch on end-of-speech, and streams the 24kHz reply straight to speakers. |
| `01_benchmark_raw.py` | Eight-way head-to-head TTFA benchmark (`NONE`, `LOW`, `MEDIUM`, `HIGH`) comparing `gemini-4-live` against `gemini-3.8-live` and `gemini-3.8-live-extended-thinking` across short (4.5s) and long (27.6s) multi-turn audio with manual VAD (`activity_start` / `activity_end`). |
| `02_live_translate_cli.py` | Live microphone speech-to-speech translator using `gemini-4-live-translate` and `TranslationConfig(target_language_code=...)`. |
| `03_livekit_agent.py` | LiveKit Agents 1.9 WebRTC voice agent wired to `gemini-4-live` (`v1beta`, `thinking_level="MINIMAL"`) with real-time turn TTFA and mid-sentence barge-in telemetry. |

## Setup

Requires Python 3.11 or 3.12.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Add your Google AI Studio key (`GEMINI_API_KEY` and `GOOGLE_API_KEY`) to `.env`. LiveKit Cloud credentials (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`) are only needed for `03_livekit_agent.py dev`.

## Quick start

```bash
# 1. Live audio round-trip with millisecond stopwatch
python 00_live_roundtrip.py
python 00_live_roundtrip.py --wav sample_turn2_16k.wav --thinking HIGH

# 2. Full 8-way benchmark (Gemini 4 Live vs Gemini 3.8 Live)
python 01_benchmark_raw.py --preset matrix --runs 3 --out matrix_results.json

# 3. Real-time speech-to-speech translation (wear headphones)
python 02_live_translate_cli.py --target en

# 4. LiveKit agent (local console mode, no LiveKit Cloud account required)
python 03_livekit_agent.py console --log-level INFO

# 5. LiveKit WebRTC browser mode (connect via LiveKit Cloud Console)
python 03_livekit_agent.py dev --log-level INFO
```

> Note: On macOS, `00_live_roundtrip.py` and `01_benchmark_raw.py` automatically generate 16kHz PCM WAV test clips using `say` and `afconvert`. On Linux/Windows, pass your own 16kHz 16-bit mono PCM WAV via `--wav` / `--wav1` / `--wav2`.
