"""Ask Claude whether the hardware meets a game's (or emulator's) minimum requirements."""
from typing import Literal

import anthropic
from pydantic import BaseModel

MODEL = "claude-haiku-5-5"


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


async def check(requirements: str, hardware: str, client: anthropic.AsyncAnthropic) -> Verdict:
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
