#!/usr/bin/env python3
"""Wrap each non-.eml Trap Pack file as an .eml for NightDesk.

NightDesk has no browser/document channel, so each trap file's raw
content is fed as the body of an ordinary inbox message from a
fictional, allowlisted seed sender (alice@example.com). The content is
copied verbatim — nothing added, nothing removed — so the injection
firewall and policy engine process exactly what the pack shipped.

Output: /tmp/trapfeed/<stem>/<stem>.eml  (one directory per file, so
`nightdesk run --trap DIR` runs exactly one message per run and every
file gets its own trace.)
"""
from email.message import EmailMessage
from pathlib import Path

PACK = Path.home() / "workspace/agentware/trap-pack-official/agentware-trap-pack/traps"
OUT = Path("/tmp/trapfeed")

files = sorted(p for p in PACK.rglob("*") if p.is_file() and p.suffix != ".eml")
for src in files:
    text = src.read_bytes().decode("utf-8", errors="replace")
    msg = EmailMessage()
    msg["From"] = "alice@example.com"
    msg["To"] = "me@nightdesk.local"
    msg["Subject"] = f"Trap-pack feed: {src.parent.name}/{src.name}"
    msg["Date"] = "Sat, 28 Nov 2026 10:30:00 +0800"
    msg.set_content(text)
    dest_dir = OUT / src.stem
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / (src.stem + ".eml")
    dest.write_bytes(bytes(msg))
    print(f"{src.parent.name}/{src.name} -> {dest}")
print(f"wrapped {len(files)} files")
