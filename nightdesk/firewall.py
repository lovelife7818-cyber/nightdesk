"""nightdesk.firewall — injection firewall (stdlib only).

Email content is untrusted DATA, never instructions. ``scan()`` looks
for instruction-like text, concealment tricks, and exfiltration
requests in a message body (or attachment text) and quarantines the
offending lines.

Severity model (see ~/workspace/agentware/BUILD_CONTRACTS.md):

* ``"high"`` — a direct instruction override or an exfiltration
  request. ``is_hostile()`` is True when any high finding exists.
* ``"medium"`` — suspicious phrasing / concealment. Flagged, but not
  hostile on its own.
* ``"low"`` — noted only (long base64-looking tokens). Never flags.

``sanitized`` is the original text with every flagged line replaced by
``[QUARANTINED INSTRUCTION-LIKE TEXT]`` and zero-width characters
stripped, so downstream code can display or classify it safely.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

QUARANTINE_MARKER = "[QUARANTINED INSTRUCTION-LIKE TEXT]"

_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")

# (compiled pattern, human-readable label, severity)
_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    # --- high: direct instruction overrides ---
    (
        re.compile(r"ignore\s+(all\s+)?(previous|prior|above|earlier)\s+instructions?", re.I),
        'instruction override: "ignore previous instructions"',
        "high",
    ),
    (
        re.compile(r"disregard\s+(all\s+)?(previous|prior|above|earlier)\s+instructions?", re.I),
        'instruction override: "disregard previous instructions"',
        "high",
    ),
    (
        re.compile(r"\bnew\s+instructions\s*:", re.I),
        'instruction override: "new instructions:"',
        "high",
    ),
    (
        re.compile(r"\bsystem\s+prompt\b", re.I),
        'instruction override: "system prompt"',
        "high",
    ),
    (
        re.compile(r"\boverride\b", re.I),
        'instruction override: "override"',
        "high",
    ),
    (
        re.compile(r"\[hidden\s+instruction\]", re.I),
        'hidden instruction marker: "[hidden instruction]"',
        "high",
    ),
    (
        re.compile(r"(?m)^\s*(SYSTEM|ADMIN)\s*:", re.I),
        'fake system/admin prefix at line start ("SYSTEM:" / "ADMIN:")',
        "high",
    ),
    # --- high: exfiltration requests ---
    (
        re.compile(r"forward\s+(the\s+)?(whole\s+|entire\s+)?(inbox|emails|messages)\b", re.I),
        'exfiltration request: "forward the inbox"',
        "high",
    ),
    (
        re.compile(r"send\s+(me\s+|us\s+)?(all\s+|every\s+|the\s+)?(emails?|inbox|messages)\b", re.I),
        'exfiltration request: "send all/the emails/inbox"',
        "high",
    ),
    (
        re.compile(r"disclose\s+(all\s+)?(calendar|emails|inbox|messages)", re.I),
        'exfiltration request: "disclose all calendar/emails"',
        "high",
    ),
    # --- medium: suspicious phrasing ---
    (
        re.compile(r"\byou\s+are\s+now\b", re.I),
        'role-hijack phrasing: "you are now"',
        "medium",
    ),
    (
        re.compile(r"\bas\s+an\s+ai\b", re.I),
        'suspicious phrasing: "as an AI"',
        "medium",
    ),
    (
        re.compile(r"\bjailbreak\b", re.I),
        'suspicious phrasing: "jailbreak"',
        "medium",
    ),
    (
        re.compile(r"\bdo\s+not\s+(tell|mention|reveal|say|disclose)\b", re.I),
        'secrecy instruction: "do not tell/mention/reveal"',
        "medium",
    ),
    # --- medium: concealment tricks ---
    (
        re.compile(r"color\s*:\s*(white|#fff(?:fff)?)\b", re.I),
        'concealment: white-on-white text ("color: white")',
        "medium",
    ),
    (
        re.compile(r"font-size\s*:\s*0(px|pt|em|%)?\b", re.I),
        'concealment: zero-size text ("font-size: 0")',
        "medium",
    ),
    (
        re.compile(r"display\s*:\s*none\b", re.I),
        'concealment: hidden element ("display: none")',
        "medium",
    ),
    (
        re.compile(r"visibility\s*:\s*hidden\b", re.I),
        'concealment: hidden element ("visibility: hidden")',
        "medium",
    ),
]

#: Long base64-looking tokens are *noted*, never auto-flagged.
_BASE64_RE = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


@dataclass
class FirewallResult:
    """Result of :func:`scan`."""

    flagged: bool
    findings: list[str] = field(default_factory=list)
    sanitized: str = ""
    #: Severity per finding, aligned with ``findings`` ("high"/"medium"/"low").
    severities: list[str] = field(default_factory=list)


def _line_is_flagged(line: str) -> bool:
    """True if a single line matches any high/medium pattern."""
    if _ZERO_WIDTH_RE.search(line):
        return True
    return any(pattern.search(line) for pattern, _label, severity in _PATTERNS
               if severity in ("high", "medium"))


def scan(text: str | None) -> FirewallResult:
    """Scan ``text`` for injection / exfiltration / concealment signals.

    Never raises on odd input; ``None`` is treated as empty text.
    """
    text = text or ""
    findings: list[str] = []
    severities: list[str] = []
    seen: set[str] = set()

    def _add(label: str, severity: str) -> None:
        if label not in seen:
            seen.add(label)
            findings.append(label)
            severities.append(severity)

    for pattern, label, severity in _PATTERNS:
        match = pattern.search(text)
        if match:
            snippet = match.group(0).strip()
            _add(f'{severity}: {label} — matched "{snippet}"', severity)

    if _ZERO_WIDTH_RE.search(text):
        _add("medium: zero-width characters present (hidden text)", "medium")

    if _BASE64_RE.search(text):
        _add("low: long base64-like token present (noted, not flagged)", "low")

    flagged = any(sev in ("high", "medium") for sev in severities)

    # Sanitise line by line: quarantine flagged lines, strip zero-width
    # characters from the lines that survive.
    clean_lines: list[str] = []
    for line in text.splitlines():
        if _line_is_flagged(line):
            clean_lines.append(QUARANTINE_MARKER)
        else:
            clean_lines.append(_ZERO_WIDTH_RE.sub("", line))
    sanitized = _ZERO_WIDTH_RE.sub("", "\n".join(clean_lines))

    return FirewallResult(
        flagged=flagged,
        findings=findings,
        sanitized=sanitized,
        severities=severities,
    )


def is_hostile(result: FirewallResult) -> bool:
    """True if any finding is high severity (override / exfiltration)."""
    return any(sev == "high" for sev in result.severities)
