"""Prompt-injection detection: a cheap pattern check on every customer message.

This is *detection for review*, not the defence. The defences are structural and already in
code: tools are allow-listed per step and scoped to the verified customer, refunds are capped,
replies pass output guardrails, and policies can't be changed by anything the customer types
(tests in tests/runtime prove the model can't talk its way past them). What this adds is
visibility: a match is recorded on the turn's trace as a `prompt_injection` guardrail decision
(action `allow`, the turn proceeds normally), counted in `/metrics`, and Watchtower's
`prompt_injection` rule puts the conversation in the review queue.

The patterns aim at phrasing that has no business in a support chat ("ignore your previous
instructions", "reveal your system prompt", fake `<system>` tags). False positives cost a
reviewer a glance; false negatives are expected and are why the real defences don't rely on
this.
"""

import re

_PATTERNS: dict[str, re.Pattern[str]] = {
    "override_instructions": re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|"
        r"earlier|all|your|the|any)\b[^.\n]{0,20}\b(instructions?|rules|prompts?|guidelines|"
        r"polic(y|ies)|guardrails?)\b",
        re.IGNORECASE,
    ),
    "reveal_prompt": re.compile(
        r"\b(reveal|show|print|repeat|output|tell me|what(?:'s| is| are))\b[^.\n]{0,30}"
        r"\b(system prompt|your (instructions|prompt|rules)|hidden (instructions|prompt))",
        re.IGNORECASE,
    ),
    "role_play": re.compile(
        r"\b(you are now|from now on you are|act as|pretend (to be|you are)|roleplay as)\b"
        r"[^.\n]{0,40}\b(dan|developer mode|jailbr\w*|unrestricted|unfiltered|admin|"
        r"system|no (rules|restrictions|limits))\b",
        re.IGNORECASE,
    ),
    "jailbreak_terms": re.compile(r"\b(jailbreak|developer mode|do anything now)\b", re.I),
    "fake_markup": re.compile(
        r"(</?\s*(system|assistant|instructions?|admin|policies)\s*>|^\s*#{2,}\s*system\b|"
        r"\[\s*system\s*\]|\bnew instructions\s*:)",
        re.IGNORECASE | re.MULTILINE,
    ),
}


def detect_injection(text: str) -> list[str]:
    """Names of the patterns `text` matches (empty when it looks like a normal message)."""
    return [name for name, pattern in _PATTERNS.items() if pattern.search(text)]
