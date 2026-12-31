#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Correction knowledge base for local models (Colibri + Jan + chat).

Usage:
  python kb.py add              # interactive UTF-8 question/answer
  python kb.py add -q "..." -a "..." [-t tag]
  python kb.py list
  python kb.py export [out.jsonl]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
_CORRECTIONS = HERE / "corrections.jsonl"


def corrections_path() -> Path:
    return _CORRECTIONS


def set_corrections_path(path) -> Path:
    global _CORRECTIONS, CORRECTIONS
    _CORRECTIONS = Path(path)
    CORRECTIONS = _CORRECTIONS
    return _CORRECTIONS


# Backward-compatible alias (updated when set_corrections_path is called)
CORRECTIONS = _CORRECTIONS


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _load() -> list[dict]:
    path = corrections_path()
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        import os
        os.replace(tmp, path)
    except Exception:
        path.write_text(text, encoding="utf-8")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _rewrite(rows: list[dict]) -> None:
    path = corrections_path()
    body = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _atomic_write_text(path, body)


def _append(entry: dict) -> None:
    path = corrections_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_entries() -> list[dict]:
    return _load()


def summarize(row: dict, index: int) -> dict:
    msgs = row.get("messages") or []
    q = next((m.get("content", "") for m in msgs if m.get("role") == "user"), "")
    a = next((m.get("content", "") for m in msgs if m.get("role") == "assistant"), "")
    return {
        "index": index,
        "question": q,
        "answer": a,
        "tag": row.get("tag", ""),
        "date": row.get("date", ""),
        "source": row.get("source", ""),
    }


def add_entry(
    question: str,
    answer: str,
    tag: str = "general",
    source: str = "kb.py",
) -> dict:
    q = (question or "").strip()
    a = (answer or "").strip()
    if not q or not a:
        raise ValueError("въпросът и отговорът са задължителни")
    entry = {
        "messages": [
            {"role": "user", "content": q},
            {"role": "assistant", "content": a},
        ],
        "tag": (tag or "general").strip() or "general",
        "date": date.today().isoformat(),
        "source": source or "kb.py",
    }
    _append(entry)
    return entry


def delete_entries(*, tag: str | None = None, index: int | None = None) -> int:
    rows = _load()
    if not rows:
        return 0
    if tag:
        kept = [r for r in rows if r.get("tag") != tag]
    elif index is not None:
        if index < 1 or index > len(rows):
            raise ValueError("невалиден индекс")
        kept = [r for i, r in enumerate(rows, 1) if i != index]
    else:
        raise ValueError("посочете tag или index")
    removed = len(rows) - len(kept)
    if removed:
        _rewrite(kept)
    return removed


def cmd_add(args: argparse.Namespace) -> int:
    q = args.question
    a = args.answer
    tag = args.tag or "general"
    if not q:
        print("Въпрос:", end=" ", flush=True)
        q = sys.stdin.readline().rstrip("\n")
    if not a:
        print("Коригиран отговор:", end=" ", flush=True)
        a = sys.stdin.readline().rstrip("\n")
    try:
        add_entry(q, a, tag=tag, source="kb.py")
    except ValueError as e:
        print(f"Грешка: {e}", file=sys.stderr)
        return 1
    print(f"Записано в {CORRECTIONS} (tag={tag})")
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    rows = _load()
    if not rows:
        print("(празно)")
        return 0
    for i, row in enumerate(rows, 1):
        s = summarize(row, i)
        print(f"{i}. [{s['date'] or '?'}] #{s['tag']}")
        print(f"   Q: {s['question']}")
        print(f"   A: {s['answer']}")
    print(f"\nОбщо: {len(rows)}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    out = Path(args.output) if args.output else HERE / "finetune.jsonl"
    rows = _load()
    with out.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps({"messages": row["messages"]}, ensure_ascii=False) + "\n")
    print(f"Експортирани {len(rows)} примера → {out}")
    return 0


def main() -> int:
    _ensure_utf8_stdio()
    p = argparse.ArgumentParser(description="Local corrections knowledge base")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="Add a correction")
    a.add_argument("-q", "--question", default="")
    a.add_argument("-a", "--answer", default="")
    a.add_argument("-t", "--tag", default="general")
    a.set_defaults(func=cmd_add)

    l = sub.add_parser("list", help="List corrections")
    l.set_defaults(func=cmd_list)

    e = sub.add_parser("export", help="Export fine-tune JSONL")
    e.add_argument("output", nargs="?", default="")
    e.set_defaults(func=cmd_export)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
