#!/usr/bin/env python3
"""
Experiment 1: Raw `google-genai` Multi-Turn TTFA Benchmark (Apples-to-Apples)
=============================================================================
Supports per-model thinking overrides via `model:THINKING` syntax, plus a
built-in `--preset matrix` for clean apples-to-apples comparison:
  - Fast pair: `gemini-4-live:NONE` vs `gemini-3.8-live:NONE`
  - High-thinking pair: `gemini-4-live:HIGH` vs `gemini-3.8-live-extended-thinking:HIGH`

Examples:
  # Run the full 4-way apples-to-apples matrix
  python 01_benchmark_raw.py --preset matrix --runs 3

  # Custom pairs using model:THINKING syntax
  python 01_benchmark_raw.py --models gemini-4-live:NONE,gemini-3.8-live:NONE --runs 3
  python 01_benchmark_raw.py --models gemini-4-live:HIGH,gemini-3.8-live-extended-thinking:HIGH --runs 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

load_dotenv()
console = Console()

DEFAULT_PROMPT_T1 = "In one short sentence, explain why WebRTC beats WebSockets for voice."
DEFAULT_PROMPT_T2 = (
    "Okay, quick follow-up with real numbers. My voice app has a 600 millisecond latency budget. "
    "Network round-trip is 180 milliseconds, LiveKit adds 40 milliseconds, VAD silence detection is "
    "250 milliseconds, and model inference is 390 milliseconds. What is my exact total latency right now, "
    "how many milliseconds over budget am I, and if I cut VAD in half and drop network latency to "
    "30 milliseconds, do I pass the budget?"
)

PRESETS = {
    "matrix": [
        ("gemini-4-live", "NONE"),
        ("gemini-3.8-live", "NONE"),
        ("gemini-4-live", "LOW"),
        ("gemini-3.8-live-extended-thinking", "LOW"),
        ("gemini-4-live", "MEDIUM"),
        ("gemini-3.8-live-extended-thinking", "MEDIUM"),
        ("gemini-4-live", "HIGH"),
        ("gemini-3.8-live-extended-thinking", "HIGH"),
    ],
    "fast": [
        ("gemini-4-live", "NONE"),
        ("gemini-3.8-live", "NONE"),
    ],
    "low": [
        ("gemini-4-live", "LOW"),
        ("gemini-3.8-live-extended-thinking", "LOW"),
    ],
    "medium": [
        ("gemini-4-live", "MEDIUM"),
        ("gemini-3.8-live-extended-thinking", "MEDIUM"),
    ],
    "high": [
        ("gemini-4-live", "HIGH"),
        ("gemini-3.8-live-extended-thinking", "HIGH"),
    ],
}

SAMPLE_RATE_IN = 16000
SAMPLE_RATE_OUT = 24000
CHUNK_MS = 100
CHUNK_BYTES = int(SAMPLE_RATE_IN * 2 * (CHUNK_MS / 1000))  # 16-bit mono PCM


def ensure_sample_wav(wav_path: Path, text: str) -> Path:
    """Create a 16kHz 16-bit mono PCM WAV on macOS using `say` + `afconvert`."""
    if wav_path.exists():
        return wav_path

    if sys.platform != "darwin":
        raise FileNotFoundError(
            f"{wav_path} not found. On non-macOS systems, provide a 16kHz 16-bit mono PCM WAV."
        )

    console.print(f"[dim]Generating 16kHz test clip via macOS `say` -> {wav_path}...[/dim]")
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
                f"LEI16@{SAMPLE_RATE_IN}",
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
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE_IN:
            raise ValueError(
                f"Expected 16kHz 16-bit mono PCM WAV, got "
                f"{wf.getframerate()}Hz / {wf.getsampwidth() * 8}-bit / {wf.getnchannels()}ch"
            )
        return wf.readframes(wf.getnframes())


def save_pcm_24k(out_path: Path, pcm_bytes: bytes) -> None:
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE_OUT)
        wf.writeframes(pcm_bytes)


def extract_audio_chunk(response) -> bytes | None:
    """Safely extract raw audio bytes from a Live API response message."""
    data = getattr(response, "data", None)
    if data:
        return data

    server_content = getattr(response, "server_content", None)
    if not server_content:
        return None
    model_turn = getattr(server_content, "model_turn", None)
    if not model_turn or not getattr(model_turn, "parts", None):
        return None

    chunks: list[bytes] = []
    for part in model_turn.parts:
        inline = getattr(part, "inline_data", None)
        if inline and getattr(inline, "data", None):
            chunks.append(inline.data)
    return b"".join(chunks) if chunks else None


def build_config(thinking: str, voice: str | None, disable_vad: bool) -> types.LiveConnectConfig:
    kwargs: dict = {
        "response_modalities": ["AUDIO"],
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "system_instruction": types.Content(
            parts=[types.Part(text="Answer concisely in 1-2 short spoken sentences.")]
        ),
    }

    if disable_vad:
        kwargs["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        )

    if voice:
        kwargs["speech_config"] = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
            )
        )

    if thinking.upper() != "NONE":
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking.upper())

    return types.LiveConnectConfig(**kwargs)


async def send_and_measure_turn(
    session,
    mode: str,
    pcm_input: bytes | None,
    prompt_text: str,
    realtime_pace: bool,
    manual_vad: bool,
) -> dict:
    """Send one turn on an existing Live session and measure TTFA (ms)."""
    in_sec = round(len(pcm_input) / (SAMPLE_RATE_IN * 2), 2) if pcm_input else 0.0

    if mode == "audio":
        assert pcm_input is not None
        if manual_vad:
            await session.send_realtime_input(activity_start=types.ActivityStart())
        for offset in range(0, len(pcm_input), CHUNK_BYTES):
            chunk = pcm_input[offset : offset + CHUNK_BYTES]
            await session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={SAMPLE_RATE_IN}")
            )
            if realtime_pace:
                await asyncio.sleep(CHUNK_MS / 1000.0)
        t_eos = time.perf_counter()
        if manual_vad:
            await session.send_realtime_input(activity_end=types.ActivityEnd())
        else:
            await session.send_realtime_input(audio_stream_end=True)
    else:
        t_eos = time.perf_counter()
        await session.send_realtime_input(text=prompt_text)

    ttfa_ms: float | None = None
    audio_chunks: list[bytes] = []
    transcript_parts: list[str] = []

    async for response in session.receive():
        chunk = extract_audio_chunk(response)
        if chunk:
            if ttfa_ms is None:
                ttfa_ms = (time.perf_counter() - t_eos) * 1000.0
            audio_chunks.append(chunk)

        server_content = getattr(response, "server_content", None)
        if server_content:
            out_tx = getattr(server_content, "output_transcription", None)
            if out_tx and getattr(out_tx, "text", None):
                transcript_parts.append(out_tx.text)
            if getattr(server_content, "turn_complete", False):
                break

    total_ms = (time.perf_counter() - t_eos) * 1000.0
    audio_bytes = b"".join(audio_chunks)
    out_sec = round(len(audio_bytes) / (SAMPLE_RATE_OUT * 2), 2)

    return {
        "in_sec": in_sec,
        "ttfa_ms": round(ttfa_ms, 1) if ttfa_ms is not None else None,
        "total_ms": round(total_ms, 1),
        "out_sec": out_sec,
        "transcript": "".join(transcript_parts).strip(),
        "audio_bytes": audio_bytes,
    }


async def run_session_turns(
    client: genai.Client,
    model: str,
    config: types.LiveConnectConfig,
    mode: str,
    turns_spec: list[tuple[str, bytes | None, str]],
    realtime_pace: bool,
    manual_vad: bool,
) -> tuple[float, list[dict]]:
    """Open one persistent Live session and run all turns sequentially."""
    t_connect_start = time.perf_counter()
    async with client.aio.live.connect(model=model, config=config) as session:
        connect_ms = round((time.perf_counter() - t_connect_start) * 1000.0, 1)
        results: list[dict] = []
        for idx, (label, pcm_input, prompt_text) in enumerate(turns_spec):
            if idx > 0:
                await asyncio.sleep(0.3)
            turn_res = await send_and_measure_turn(
                session=session,
                mode=mode,
                pcm_input=pcm_input,
                prompt_text=prompt_text,
                realtime_pace=realtime_pace,
                manual_vad=manual_vad,
            )
            turn_res["turn_label"] = label
            results.append(turn_res)
        return connect_ms, results


def format_ms(val: float | None) -> str:
    if val is None:
        return "[red]ERR[/red]"
    color = "green" if val <= 500 else ("yellow" if val <= 900 else "red")
    return f"[bold {color}]{val:.1f} ms[/bold {color}]"


def parse_model_specs(models_arg: str, default_thinking: str, preset: str | None) -> list[tuple[str, str]]:
    if preset:
        return list(PRESETS[preset])

    specs: list[tuple[str, str]] = []
    for raw in models_arg.split(","):
        item = raw.strip()
        if not item:
            continue
        if ":" in item:
            model, th = item.rsplit(":", 1)
            specs.append((model.strip(), th.strip().upper()))
        else:
            supports_thinking = ("gemini-4" in item) or ("extended-thinking" in item)
            th = default_thinking.upper() if supports_thinking else "NONE"
            specs.append((item, th))
    return specs


async def main() -> None:
    parser = argparse.ArgumentParser(description="Raw Gemini Live API Multi-Turn TTFA Benchmark")
    parser.add_argument(
        "--preset",
        choices=list(PRESETS.keys()),
        default=None,
        help="Built-in preset: matrix (all 8), fast (NONE), low (LOW), medium (MEDIUM), high (HIGH)",
    )
    parser.add_argument(
        "--models",
        default="gemini-4-live:NONE,gemini-3.8-live:NONE",
        help="Comma-separated model[:THINKING] specs (e.g. gemini-4-live:NONE,gemini-3.8-live:NONE)",
    )
    parser.add_argument("--runs", type=int, default=3, help="Number of runs per config (default: 3)")
    parser.add_argument("--turns", type=int, choices=[1, 2], default=2, help="1=short only, 2=short + long")
    parser.add_argument("--mode", choices=["audio", "text"], default="audio", help="Input mode")
    parser.add_argument("--wav1", type=Path, default=Path("sample_turn1_16k.wav"), help="Turn 1 16kHz PCM WAV")
    parser.add_argument("--wav2", type=Path, default=Path("sample_turn2_16k.wav"), help="Turn 2 16kHz PCM WAV")
    parser.add_argument("--prompt1", default=DEFAULT_PROMPT_T1, help="Turn 1 prompt (short)")
    parser.add_argument("--prompt2", default=DEFAULT_PROMPT_T2, help="Turn 2 prompt (long follow-up)")
    parser.add_argument("--thinking", default="NONE", help="Default thinking level if omitted in --models")
    parser.add_argument("--voice", default="Puck", help="Prebuilt voice name (empty string for default)")
    parser.add_argument(
        "--auto-vad",
        action="store_true",
        help="Keep server-side automatic VAD enabled (default: disabled, uses explicit activity_start/end)",
    )
    parser.add_argument("--burst", action="store_true", help="Send audio chunks without 100ms real-time pacing")
    parser.add_argument("--save-audio", action="store_true", help="Save Run 1 reply audio per turn to WAV")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON output file")
    args = parser.parse_args()

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        console.print("[bold red]Missing GEMINI_API_KEY (or GOOGLE_API_KEY) in environment / .env[/bold red]")
        sys.exit(1)

    manual_vad = (args.mode == "audio") and (not args.auto_vad)
    model_specs = parse_model_specs(args.models, args.thinking, args.preset)

    turns_spec: list[tuple[str, bytes | None, str]] = []
    if args.mode == "audio":
        pcm1 = load_pcm_16k(ensure_sample_wav(args.wav1, args.prompt1))
        turns_spec.append(("T1 Short", pcm1, args.prompt1))
        if args.turns == 2:
            pcm2 = load_pcm_16k(ensure_sample_wav(args.wav2, args.prompt2))
            turns_spec.append(("T2 Long", pcm2, args.prompt2))
    else:
        turns_spec.append(("T1 Short", None, args.prompt1))
        if args.turns == 2:
            turns_spec.append(("T2 Long", None, args.prompt2))

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    vad_label = "OFF (explicit activity_start/end)" if manual_vad else "ON (server auto-VAD)"
    in_desc = " | ".join(
        f"{lbl}: {len(pcm)/(SAMPLE_RATE_IN*2):.1f}s" if pcm else f"{lbl}: text"
        for lbl, pcm, _ in turns_spec
    )
    spec_desc = ", ".join(f"{m} ({th})" for m, th in model_specs)

    console.print(
        Panel.fit(
            f"[bold cyan]Gemini Live API — Raw WebSocket TTFA Benchmark[/bold cyan]\n"
            f"Configs: [yellow]{spec_desc}[/yellow]\n"
            f"VAD: [green]{vad_label}[/green] | Turns: [dim]{in_desc}[/dim] | Runs: {args.runs}",
            border_style="cyan",
        )
    )

    all_records: list[dict] = []
    summary_rows: list[dict] = []

    for model, thinking_for_model in model_specs:
        console.print(f"\n[bold]>>> Benchmarking [cyan]{model}[/cyan] [magenta](Thinking={thinking_for_model})[/magenta]...[/bold]")
        config = build_config(
            thinking=thinking_for_model,
            voice=args.voice or None,
            disable_vad=manual_vad,
        )

        table = Table(
            title=f"{model} (Thinking={thinking_for_model}, VAD={'OFF' if manual_vad else 'ON'})",
            show_lines=True,
        )
        table.add_column("Run", style="bold white", no_wrap=True)
        table.add_column("WS Connect", justify="right", style="dim")
        for lbl, pcm, _ in turns_spec:
            col_title = f"{lbl} ({len(pcm)/(SAMPLE_RATE_IN*2):.1f}s in)" if pcm else f"{lbl} (text)"
            table.add_column(col_title, justify="right")

        connects: list[float] = []
        per_turn_vals: dict[str, list[float]] = {lbl: [] for lbl, _, _ in turns_spec}
        model_runs: list[dict] = []

        for i in range(1, args.runs + 1):
            try:
                connect_ms, turn_results = await run_session_turns(
                    client=client,
                    model=model,
                    config=config,
                    mode=args.mode,
                    turns_spec=turns_spec,
                    realtime_pace=not args.burst,
                    manual_vad=manual_vad,
                )
            except Exception as exc:
                console.print(f"  Run {i}/{args.runs}: [bold red]ERROR[/bold red] — {exc}")
                continue

            connects.append(connect_ms)
            row_cells = [f"Run {i}", f"{connect_ms:.0f} ms"]
            clean_turns: list[dict] = []
            log_parts: list[str] = []

            for tr in turn_results:
                lbl = tr["turn_label"]
                ttfa = tr["ttfa_ms"]
                if ttfa is not None:
                    per_turn_vals[lbl].append(ttfa)
                row_cells.append(f"{format_ms(ttfa)} [dim](out {tr['out_sec']:.1f}s)[/dim]")
                log_parts.append(f"{lbl}={format_ms(ttfa)}")

                if args.save_audio and i == 1 and tr["audio_bytes"]:
                    tag = lbl.lower().replace(" ", "_")
                    out_wav = Path(f"reply_{model.replace('/', '_')}_{thinking_for_model.lower()}_{tag}.wav")
                    save_pcm_24k(out_wav, tr["audio_bytes"])

                clean_turns.append({k: v for k, v in tr.items() if k != "audio_bytes"})

            table.add_row(*row_cells)
            console.print(f"  Run {i}/{args.runs} [dim](WS {connect_ms:.0f}ms)[/dim]: " + "  |  ".join(log_parts))
            if i == 1 and turn_results and turn_results[-1].get("transcript"):
                console.print(f"  [dim]Sample Reply ({turn_results[-1]['turn_label']}): {turn_results[-1]['transcript']}[/dim]")
            model_runs.append({"run": i, "connect_ms": connect_ms, "turns": clean_turns})
            await asyncio.sleep(0.5)

        if connects:
            avg_connect = statistics.mean(connects)
            avg_cells = [
                "[bold cyan]Average[/bold cyan]",
                f"[cyan]{avg_connect:.0f} ms[/cyan]",
            ]
            turn_avgs: dict[str, float | None] = {}
            for lbl, _, _ in turns_spec:
                vals = per_turn_vals[lbl]
                avg_val = statistics.mean(vals) if vals else None
                turn_avgs[lbl] = avg_val
                avg_cells.append(format_ms(avg_val) if avg_val is not None else "-")
            table.add_row(*avg_cells)

            summary_rows.append(
                {
                    "model": model,
                    "thinking": thinking_for_model,
                    "avg_connect_ms": avg_connect,
                    "turn_avgs": turn_avgs,
                }
            )

        console.print()
        console.print(table)
        all_records.append(
            {
                "model": model,
                "thinking": thinking_for_model,
                "manual_vad": manual_vad,
                "runs": model_runs,
            }
        )

    # Final side-by-side summary when comparing multiple configs
    if len(summary_rows) > 1:
        summary_table = Table(title="Side-by-Side Average TTFA Comparison", show_lines=True)
        summary_table.add_column("Model", style="cyan", no_wrap=True)
        summary_table.add_column("Thinking", style="magenta", no_wrap=True)
        summary_table.add_column("WS Connect", justify="right", style="dim")
        for lbl, pcm, _ in turns_spec:
            col_title = f"{lbl} Avg ({len(pcm)/(SAMPLE_RATE_IN*2):.1f}s)" if pcm else f"{lbl} Avg"
            summary_table.add_column(col_title, justify="right")

        for s in summary_rows:
            cells = [s["model"], s["thinking"], f"{s['avg_connect_ms']:.0f} ms"]
            for lbl, _, _ in turns_spec:
                cells.append(format_ms(s["turn_avgs"].get(lbl)))
            summary_table.add_row(*cells)

        console.print()
        console.print(summary_table)

    if args.out:
        args.out.write_text(json.dumps(all_records, indent=2), encoding="utf-8")
        console.print(f"[dim]Saved JSON report -> {args.out}[/dim]")


if __name__ == "__main__":
    asyncio.run(main())
