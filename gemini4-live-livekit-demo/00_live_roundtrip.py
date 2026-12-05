#!/usr/bin/env python3
"""
Gemini 4 Live — Live Audio Round-Trip Test
==========================================
Plays the input audio out loud while streaming it chunk-by-chunk to Gemini 4 Live,
runs a live millisecond stopwatch on end-of-speech, freezes the exact TTFA (ms),
and immediately streams the voice reply back through the speakers.

Usage:
  python 00_live_roundtrip.py
  python 00_live_roundtrip.py --wav sample_turn2_16k.wav
  python 00_live_roundtrip.py --thinking MEDIUM
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import sounddevice as sd
from dotenv import load_dotenv
from google import genai
from google.genai import types
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

load_dotenv()
console = Console()

DEFAULT_PROMPT = "In one short sentence, explain why WebRTC beats WebSockets for voice."
IN_RATE = 16000
OUT_RATE = 24000
CHUNK_MS = 100
CHUNK_BYTES = int(IN_RATE * 2 * (CHUNK_MS / 1000))  # 16-bit mono PCM


def ensure_sample_wav(wav_path: Path, text: str) -> Path:
    if wav_path.exists():
        return wav_path
    if sys.platform != "darwin":
        raise FileNotFoundError(f"{wav_path} not found. Pass a 16kHz 16-bit mono PCM WAV via --wav.")

    with tempfile.NamedTemporaryFile(suffix=".aiff", delete=False) as tmp:
        aiff_path = Path(tmp.name)
    try:
        subprocess.run(["say", "-o", str(aiff_path), text], check=True)
        subprocess.run(
            [
                "afconvert",
                "-f",
                "WAVE",
                "-d",
                f"LEI16@{IN_RATE}",
                "-c",
                "1",
                str(aiff_path),
                str(wav_path),
            ],
            check=True,
        )
    finally:
        if aiff_path.exists():
            aiff_path.unlink()
    return wav_path


def load_pcm_16k(wav_path: Path) -> bytes:
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != IN_RATE:
            raise ValueError(
                f"Expected 16kHz 16-bit mono PCM WAV, got "
                f"{wf.getframerate()}Hz / {wf.getsampwidth() * 8}-bit / {wf.getnchannels()}ch"
            )
        return wf.readframes(wf.getnframes())


def extract_audio_chunk(response) -> bytes | None:
    data = getattr(response, "data", None)
    if data:
        return data
    sc = getattr(response, "server_content", None)
    if not sc or not getattr(sc, "model_turn", None):
        return None
    parts = getattr(sc.model_turn, "parts", None) or []
    chunks = [p.inline_data.data for p in parts if getattr(p, "inline_data", None) and p.inline_data.data]
    return b"".join(chunks) if chunks else None


def render_panel(
    model: str,
    thinking: str,
    stage: str,
    connect_ms: float | None,
    elapsed_ms: float | None,
    ttfa_ms: float | None,
    in_sec: float,
    out_sec: float,
    transcript: str,
) -> Panel:
    lines = Text()
    lines.append(f"Model: ", style="dim")
    lines.append(f"{model}", style="bold cyan")
    lines.append(f"   Thinking: ", style="dim")
    lines.append(f"{thinking}", style="bold magenta")
    if connect_ms is not None:
        lines.append(f"   WS Connect: ", style="dim")
        lines.append(f"{connect_ms:.0f} ms", style="white")
    lines.append("\n\n")

    lines.append("Status: ", style="dim")
    if stage == "connecting":
        lines.append("🔌 Connecting to Gemini Live WebSocket...\n", style="bold yellow")
    elif stage == "sending":
        lines.append(f"🎙️  Playing & streaming sample input ({in_sec:.1f}s)...\n", style="bold cyan")
    elif stage == "waiting":
        lines.append("⏱️  Input ended! Waiting for first audio byte...\n", style="bold yellow")
    elif stage == "playing":
        lines.append("🔊 Streaming Gemini 4 Live reply...\n", style="bold green")
    elif stage == "done":
        lines.append("✅ Complete!\n", style="bold green")

    lines.append("\n")
    if ttfa_ms is not None:
        color = "green" if ttfa_ms <= 500 else ("yellow" if ttfa_ms <= 900 else "red")
        lines.append("TTFA (End-of-Speech → First Audio):  ", style="bold white")
        lines.append(f"{ttfa_ms:.1f} ms\n", style=f"bold {color}")
    elif elapsed_ms is not None:
        lines.append("TTFA Stopwatch:                      ", style="bold white")
        lines.append(f"{elapsed_ms:.0f} ms ...\n", style="bold yellow")
    else:
        lines.append("TTFA Stopwatch:                      ", style="dim")
        lines.append("waiting for end of input\n", style="dim")

    if out_sec > 0:
        lines.append(f"Reply Audio Streamed:                ", style="dim")
        lines.append(f"{out_sec:.2f} s\n", style="white")

    if transcript.strip():
        lines.append("\nGemini: ", style="bold green")
        lines.append(transcript.strip(), style="white")

    return Panel(lines, title=f"[bold cyan]{model} — Audio Round-Trip Test[/bold cyan]", border_style="cyan", padding=(1, 2))


async def run_roundtrip(model: str, thinking: str, voice: str, wav_path: Path, prompt: str) -> None:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        console.print("[bold red]Missing GEMINI_API_KEY (or GOOGLE_API_KEY) in .env[/bold red]")
        sys.exit(1)

    pcm_input = load_pcm_16k(ensure_sample_wav(wav_path, prompt))
    in_sec = len(pcm_input) / (IN_RATE * 2)

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    config_kwargs: dict = {
        "response_modalities": ["AUDIO"],
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "realtime_input_config": types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        ),
        "system_instruction": types.Content(
            parts=[types.Part(text="Answer concisely in 1-2 crisp spoken sentences.")]
        ),
    }
    if voice:
        config_kwargs["speech_config"] = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
            )
        )
    supports_thinking = ("gemini-4" in model) or ("extended-thinking" in model)
    effective_thinking = thinking.upper() if (thinking.upper() != "NONE" and supports_thinking) else "default"
    if effective_thinking != "default":
        config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=effective_thinking)

    config = types.LiveConnectConfig(**config_kwargs)

    state = {
        "stage": "connecting",
        "connect_ms": None,
        "elapsed_ms": None,
        "ttfa_ms": None,
        "out_bytes": 0,
        "transcript": "",
    }

    def current_panel() -> Panel:
        return render_panel(
            model=model,
            thinking=effective_thinking,
            stage=state["stage"],
            connect_ms=state["connect_ms"],
            elapsed_ms=state["elapsed_ms"],
            ttfa_ms=state["ttfa_ms"],
            in_sec=in_sec,
            out_sec=state["out_bytes"] / (OUT_RATE * 2),
            transcript=state["transcript"],
        )

    with Live(current_panel(), console=console, refresh_per_second=30) as live:
        t_conn = time.perf_counter()
        async with client.aio.live.connect(model=model, config=config) as session:
            state["connect_ms"] = (time.perf_counter() - t_conn) * 1000.0
            state["stage"] = "sending"
            live.update(current_panel())

            # 1. Play input audio out loud WHILE streaming each 100ms chunk to Gemini
            await session.send_realtime_input(activity_start=types.ActivityStart())
            with sd.RawOutputStream(samplerate=IN_RATE, channels=1, dtype="int16") as in_speaker:
                for offset in range(0, len(pcm_input), CHUNK_BYTES):
                    chunk = pcm_input[offset : offset + CHUNK_BYTES]
                    await asyncio.gather(
                        session.send_realtime_input(
                            audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={IN_RATE}")
                        ),
                        asyncio.to_thread(in_speaker.write, chunk),
                    )

            # 2. Mark end-of-speech and start live stopwatch
            t_eos = time.perf_counter()
            await session.send_realtime_input(activity_end=types.ActivityEnd())
            state["stage"] = "waiting"

            stop_timer = asyncio.Event()

            async def tick_stopwatch():
                while not stop_timer.is_set():
                    state["elapsed_ms"] = (time.perf_counter() - t_eos) * 1000.0
                    live.update(current_panel())
                    await asyncio.sleep(0.03)

            timer_task = asyncio.create_task(tick_stopwatch())

            # 3. Receive streaming reply & play immediately as chunks arrive
            play_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

            async def player(out_stream: sd.RawOutputStream):
                while True:
                    chunk = await play_queue.get()
                    if chunk is None:
                        break
                    await asyncio.to_thread(out_stream.write, chunk)

            with sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16") as out_speaker:
                player_task = asyncio.create_task(player(out_speaker))
                try:
                    async for response in session.receive():
                        chunk = extract_audio_chunk(response)
                        if chunk:
                            if state["ttfa_ms"] is None:
                                state["ttfa_ms"] = (time.perf_counter() - t_eos) * 1000.0
                                stop_timer.set()
                                state["stage"] = "playing"
                            state["out_bytes"] += len(chunk)
                            await play_queue.put(chunk)
                            live.update(current_panel())

                        sc = getattr(response, "server_content", None)
                        if sc:
                            out_tx = getattr(sc, "output_transcription", None)
                            if out_tx and getattr(out_tx, "text", None):
                                state["transcript"] += out_tx.text
                                live.update(current_panel())
                            if getattr(sc, "turn_complete", False):
                                break
                finally:
                    stop_timer.set()
                    await timer_task
                    await play_queue.put(None)
                    await player_task

            state["stage"] = "done"
            live.update(current_panel())


def main() -> None:
    parser = argparse.ArgumentParser(description="Gemini 4 Live Audio Round-Trip Test")
    parser.add_argument("--model", default="gemini-4-live", help="Model ID (default: gemini-4-live)")
    parser.add_argument("--thinking", default="MINIMAL", help="MINIMAL, LOW, MEDIUM, HIGH, or NONE")
    parser.add_argument("--voice", default="Puck", help="Prebuilt voice name")
    parser.add_argument("--wav", type=Path, default=Path("sample_turn1_16k.wav"), help="16kHz PCM WAV input")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="Fallback text if --wav doesn't exist")
    args = parser.parse_args()

    try:
        asyncio.run(run_roundtrip(args.model, args.thinking, args.voice, args.wav, args.prompt))
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped.[/yellow]")


if __name__ == "__main__":
    main()
