"""Ask an LLM (Gemini if GEMINI_API_KEY is set, else Claude) whether the hardware meets minimum requirements."""
from typing import Literal

import anthropic
from google import genai
from google.genai import types
from pydantic import BaseModel

from backlog.sources import record_request

MODEL = "claude-haiku-5-5"
GEMINI_MODEL = "gemini-2.5-flash-lite"  # cheapest Gemini text model, has a free tier


class Verdict(BaseModel):
    verdict: Literal["runs", "no"]
    reason: str


def build_prompt(requirements: str, hardware: str) -> str:
    return (
        "Decide whether this machine meets the MINIMUM system requirements below. "
        "Compare CPU, GPU (including VRAM) and RAM; treat 'or equivalent' generously by performance class. "
        "Ignore storage and OS version differences within Windows 10/11. "
        'Answer "runs" if it meets the minimum, otherwise "no", with a one-sentence reason.\n\n'
        f"<machine>\n{hardware}\n</machine>\n\n<minimum_requirements>\n{requirements}\n</minimum_requirements>"
    )


async def check_claude(requirements: str, hardware: str, client: anthropic.AsyncAnthropic) -> Verdict:
    record_request()
    response = await client.messages.parse(
        model=MODEL,
        max_tokens=1024,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": build_prompt(requirements, hardware)}],
        output_format=Verdict,
    )
    if response.parsed_output is None:
        raise RuntimeError(f"hardware check: no verdict (stop_reason={response.stop_reason})")
    return response.parsed_output


async def check_gemini(requirements: str, hardware: str, client: genai.Client) -> Verdict:
    record_request()
    response = await client.aio.models.generate_content(
        model=GEMINI_MODEL,
        contents=build_prompt(requirements, hardware),
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Verdict,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
    if not isinstance(response.parsed, Verdict):
        raise RuntimeError(f"hardware check: no verdict ({response.text!r})")
    return response.parsed
