#!/usr/bin/env python3
"""
Experiment 2: `gemini-4-live-translate` Real-Time Mic Speech-to-Speech Interpreter
=================================================================================
Streams live microphone audio (16kHz PCM) directly to `gemini-4-live-translate`,
plays back the translated 24kHz audio stream in real time, and prints live
input/output transcriptions in the terminal.

Tip: Wear headphones so the translated speaker output doesn't loop back into your mic!

Examples:
  # Speak Chinese (or any language) -> hear English translation
  python 02_live_translate_cli.py --target en

  # Speak English -> hear Chinese translation
  python 02_live_translate_cli.py --target zh
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from google import genai
from google.genai import types
from rich.console import Console
from rich.panel import Panel

load_dotenv()
console = Console()

MODEL_ID = "gemini-4-live-translate"
IN_RATE = 16000
OUT_RATE = 24000
IN_CHUNK_FRAMES = int(IN_RATE * 0.05)  # 50ms chunks for low latency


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


async def run_translator(target_lang: str) -> None:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        console.print("[bold red]Missing GEMINI_API_KEY (or GOOGLE_API_KEY) in .env[/bold red]")
        sys.exit(1)

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        translation_config=types.TranslationConfig(
            target_language_code=target_lang,
        ),
    )

    console.print(
        Panel.fit(
            f"[bold cyan]Gemini 4 Live Translate — Real-Time Interpreter[/bold cyan]\n"
            f"Model: [yellow]{MODEL_ID}[/yellow] | Target Language: [bold green]{target_lang}[/bold green]\n"
            f"[dim]Wear headphones to prevent echo. Press Ctrl+C to stop.[/dim]",
            border_style="cyan",
        )
    )

    loop = asyncio.get_running_loop()
    mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=40)
    speaker_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)

    def mic_callback(indata, frames, time_info, status):
        if status:
            return
        pcm_bytes = indata.copy().tobytes()
        try:
            loop.call_soon_threadsafe(mic_queue.put_nowait, pcm_bytes)
        except asyncio.QueueFull:
            pass

    async with client.aio.live.connect(model=MODEL_ID, config=config) as session:
        console.print("[bold green]Connected! Start speaking into your microphone...[/bold green]\n")

        async def send_loop():
            while True:
                pcm = await mic_queue.get()
                await session.send_realtime_input(
                    audio=types.Blob(data=pcm, mime_type=f"audio/pcm;rate={IN_RATE}")
                )

        async def recv_loop():
            async for response in session.receive():
                audio = extract_audio_chunk(response)
                if audio:
                    await speaker_queue.put(audio)

                sc = getattr(response, "server_content", None)
                if not sc:
                    continue

                in_tx = getattr(sc, "input_transcription", None)
                if in_tx and getattr(in_tx, "text", None):
                    console.print(f"[dim]IN :[/dim] {in_tx.text.strip()}")

                out_tx = getattr(sc, "output_transcription", None)
                if out_tx and getattr(out_tx, "text", None):
                    console.print(f"[bold green]OUT:[/bold green] {out_tx.text.strip()}")

        async def play_loop(out_stream: sd.RawOutputStream):
            while True:
                chunk = await speaker_queue.get()
                await asyncio.to_thread(out_stream.write, chunk)

        with (
            sd.InputStream(
                samplerate=IN_RATE,
                channels=1,
                dtype="int16",
                blocksize=IN_CHUNK_FRAMES,
                callback=mic_callback,
            ),
            sd.RawOutputStream(
                samplerate=OUT_RATE,
                channels=1,
                dtype="int16",
            ) as out_stream,
        ):
            tasks = [
                asyncio.create_task(send_loop()),
                asyncio.create_task(recv_loop()),
                asyncio.create_task(play_loop(out_stream)),
            ]
            try:
                await asyncio.gather(*tasks)
            except asyncio.CancelledError:
                pass
            finally:
                for t in tasks:
                    t.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gemini 4 Live Translate CLI")
    parser.add_argument(
        "--target",
        default="en",
        help="Target BCP-47 language code (e.g. en, zh, ja, es, fr)",
    )
    args = parser.parse_args()
    try:
        asyncio.run(run_translator(args.target))
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped.[/yellow]")


if __name__ == "__main__":
    main()
