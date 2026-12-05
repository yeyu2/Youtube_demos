#!/usr/bin/env python3
"""
Experiment 3: LiveKit (`livekit-agents` >= 1.9.1) + Gemini 4 Live WebRTC Agent
==============================================================================
Tests whether Gemini 4 Live's 0.39s TTFA survives real-world WebRTC transport,
acoustic echo cancellation, and mid-sentence barge-in interruptions.

Two ways to run:
  1. Zero-config local terminal mode (no LiveKit Cloud account needed):
       python 03_livekit_agent.py console

  2. Real WebRTC browser mode (connect via https://agents-playground.livekit.io/):
       python 03_livekit_agent.py dev

Switch to WebRTC Live Translate mode:
       AGENT_MODE=translate TRANSLATE_TARGET_LANG=English python 03_livekit_agent.py dev
"""

from __future__ import annotations

import os
import statistics
import time

from dotenv import load_dotenv
from google.genai import types as genai_types
from livekit import agents
from livekit.agents import (
    Agent,
    AgentSession,
    AgentStateChangedEvent,
    UserStateChangedEvent,
)
from livekit.plugins import google
from rich.console import Console
from rich.panel import Panel

load_dotenv()

# Ensure livekit-plugins-google finds the key even if only GEMINI_API_KEY is set
if not os.getenv("GOOGLE_API_KEY") and os.getenv("GEMINI_API_KEY"):
    os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]

console = Console()

# Compatible with both google.realtime.RealtimeModel and google.beta.realtime.RealtimeModel
RealtimeModel = getattr(
    getattr(google, "realtime", None),
    "RealtimeModel",
    None,
) or google.beta.realtime.RealtimeModel


def build_instructions(mode: str, target_lang: str) -> str:
    if mode == "translate":
        return (
            f"You are a simultaneous speech interpreter. "
            f"Immediately translate everything the user says into {target_lang}. "
            f"Output ONLY the translation—no filler, no explanations, no extra commentary."
        )
    return (
        "You are a fast, sharp AI engineering voice assistant. "
        "Keep answers concise (1 to 3 sentences) unless asked to elaborate. "
        "If the user interrupts you, stop immediately and respond to the new point."
    )


class Gemini4VoiceAgent(Agent):
    def __init__(self, instructions: str) -> None:
        super().__init__(instructions=instructions)


async def entrypoint(ctx: agents.JobContext) -> None:
    model_id = os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live")
    voice = os.getenv("GEMINI_VOICE", "Puck")
    mode = os.getenv("AGENT_MODE", "assistant").strip().lower()
    target_lang = os.getenv("TRANSLATE_TARGET_LANG", "English")

    console.print(
        Panel.fit(
            f"[bold cyan]LiveKit WebRTC + Gemini 4 Live Agent[/bold cyan]\n"
            f"Model: [yellow]{model_id}[/yellow] | Voice: [magenta]{voice}[/magenta] | "
            f"Mode: [green]{mode}[/green]"
            + (f" (-> {target_lang})" if mode == "translate" else ""),
            border_style="cyan",
        )
    )

    await ctx.connect()

    thinking_level = os.getenv("GEMINI_THINKING_LEVEL", "MINIMAL").strip().upper()
    rm_kwargs: dict = {
        "model": model_id,
        "voice": voice,
        "temperature": 0.6,
        "api_version": "v1beta",
    }
    if thinking_level != "NONE" and "gemini-4" in model_id:
        rm_kwargs["thinking_config"] = genai_types.ThinkingConfig(thinking_level=thinking_level)

    realtime_model = RealtimeModel(**rm_kwargs)

    session = AgentSession(
        llm=realtime_model,
    )

    # --- Real-time Turn Latency & Barge-In Telemetry ---
    state = {
        "user_eos_ts": None,
        "agent_state": "initializing",
        "turn_latencies_ms": [],
        "barge_in_count": 0,
    }

    @session.on("user_state_changed")
    def on_user_state_changed(ev: UserStateChangedEvent) -> None:
        now = time.perf_counter()
        if ev.new_state == "speaking":
            if state["agent_state"] == "speaking":
                state["barge_in_count"] += 1
                console.print(
                    f"[bold magenta]⚡ BARGE-IN INTERRUPT #{state['barge_in_count']}[/bold magenta] "
                    f"[dim](user spoke while agent was speaking)[/dim]"
                )
            else:
                console.print("[dim]🎙️  User speaking...[/dim]")
        elif ev.old_state == "speaking" and ev.new_state == "listening":
            state["user_eos_ts"] = now
            console.print("[dim]⏹️  User finished speaking (EOS detected)[/dim]")

    @session.on("agent_state_changed")
    def on_agent_state_changed(ev: AgentStateChangedEvent) -> None:
        now = time.perf_counter()
        state["agent_state"] = ev.new_state

        if ev.new_state == "speaking" and state["user_eos_ts"] is not None:
            latency_ms = (now - state["user_eos_ts"]) * 1000.0
            state["user_eos_ts"] = None
            state["turn_latencies_ms"].append(latency_ms)

            med = statistics.median(state["turn_latencies_ms"])
            turn_num = len(state["turn_latencies_ms"])
            color = "green" if latency_ms <= 500 else ("yellow" if latency_ms <= 900 else "red")

            console.print(
                f"[bold]Turn #{turn_num}[/bold] | "
                f"WebRTC Turn TTFA: [bold {color}]{latency_ms:.0f} ms[/bold {color}] | "
                f"Median: [cyan]{med:.0f} ms[/cyan] | "
                f"Barge-ins: [magenta]{state['barge_in_count']}[/magenta]"
            )

    instructions = build_instructions(mode, target_lang)
    await session.start(
        agent=Gemini4VoiceAgent(instructions=instructions),
        room=ctx.room,
    )

    if mode == "assistant":
        await session.generate_reply(
            instructions="Greet the user in one crisp sentence and say you are ready for the latency and interruption test."
        )


if __name__ == "__main__":
    agents.cli.run_app(agents.WorkerOptions(entrypoint_fnc=entrypoint))
