"""Non-destructive Qwen3-4B-Q4_K_M.gguf double-check (audit) pass on v3 glossary JSONs."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT / "models" / "Qwen3-4B-Q4_K_M.gguf"
DATA_DIR = ROOT / "decrypted_patron_of_villains"
PORT = 18091
BASE_URL = f"http://127.0.0.1:{PORT}"

TARGETS = [
    DATA_DIR / "glossary_v3_ep01_10.json",
    DATA_DIR / "glossary_v3_ep34.json",
]

AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "remove": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["term", "reason"],
                "additionalProperties": False,
            },
        },
        "fixes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "new_term": {"type": "string"},
                    "new_type": {
                        "type": "string",
                        "enum": ["character", "place", "org", "skill", "item", "title"],
                    },
                    "new_gender": {
                        "type": "string",
                        "enum": ["M", "F", "N/A"],
                    },
                    "remove_aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "split_out_terms": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "reason": {"type": "string"},
                },
                "required": [
                    "term",
                    "new_term",
                    "new_type",
                    "new_gender",
                    "remove_aliases",
                    "split_out_terms",
                    "reason",
                ],
                "additionalProperties": False,
            },
        },
        "quarantine_review": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": ["promote", "keep_quarantined", "drop"],
                    },
                    "reason": {"type": "string"},
                },
                "required": ["term", "action", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["remove", "fixes", "quarantine_review"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are a strict QA auditor double-checking a manhwa glossary JSON.
Review ONLY the provided `entries` and `quarantined` items using each item's `context_sentence`.

Check for:
1. `remove`: Generic common nouns, generic phrases, or non-proper-nouns that slipped into `entries` (e.g. "The Grand Mansion", "Constraint", "Hand Seals", "Utterances", "The Golem Soldiers of the Labyrinth", generic "Archbishop").
2. `fixes`: Valid proper nouns in `entries` that have:
   - Wrong `type` based on `context_sentence` (e.g. "Avalon" is a crime syndicate -> `org`, not `item`; "Five Prime Sins" is a group/title -> `title`, not `skill`; "Bloodborn" is a race/title -> `title`, not `skill`).
   - Wrong `term` spelling/casing (e.g. "Deus macallion" -> "Deus Macallion", "Reenie" -> "Renee" if context says "renee", "House Palento" -> "House Palateo" if context says "palateo").
   - Bad aliases that are actually DIFFERENT people/entities or generic words (put bad aliases in `remove_aliases`, and distinct people/entities that were wrongly merged into aliases in `split_out_terms`, e.g. "Allon Palateo" wrongly merged under "Leo Palateo", or generic "the land" under "Lartania").
   - Only include entries in `fixes` that actually need a change.
3. `quarantine_review`: For each item in `quarantined`, decide:
   - `promote` if it is clearly a genuine proper noun (named character/place/org/god/title) from its context.
   - `drop` if it is a generic English word (e.g. "Savagery").
   - `keep_quarantined` if uncertain.

OUTPUT ENGLISH ONLY. Be concise and strict.
/no_think"""


def wait_for_server(timeout_s: float = 90.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE_URL}/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("llama-server did not become healthy in time")


def compact_glossary_for_audit(data: Dict[str, Any]) -> str:
    entries = [
        {
            "term": e["term"],
            "type": e["type"],
            "gender": e["gender"],
            "aliases": e.get("aliases", []),
            "context_sentence": e.get("context_sentence", ""),
        }
        for e in data.get("entries", [])
    ]
    quarantined = [
        {
            "term": q["term"],
            "type": q["type"],
            "aliases": q.get("aliases", []),
            "context_sentence": q.get("context_sentence", ""),
        }
        for q in data.get("quarantined", [])
    ]
    return json.dumps({"entries": entries, "quarantined": quarantined}, ensure_ascii=False, indent=2)


def audit_file(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    user_prompt = (
        f"Glossary file: {path.name} (episodes {data.get('episodes')})\n\n"
        f"{compact_glossary_for_audit(data)}\n\n"
        f"Audit every entry and quarantined item carefully."
    )
    payload = {
        "model": "qwen3-4b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "top_p": 0.9,
        "max_tokens": 1400,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "glossary_double_check",
                "strict": True,
                "schema": AUDIT_SCHEMA,
            },
        },
    }
    req = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    dt = round(time.perf_counter() - t0, 2)
    content = body["choices"][0]["message"]["content"]
    usage = body.get("usage", {})
    audit = json.loads(content)
    return {
        "source_file": path.name,
        "model": MODEL_PATH.name,
        "elapsed_s": dt,
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "audit": audit,
    }


def main() -> None:
    cmd = [
        "llama-server",
        "-m", str(MODEL_PATH),
        "--host", "127.0.0.1",
        "--port", str(PORT),
        "-ngl", "99",
        "-t", "4",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-c", "8192",
        "-np", "1",
        "-b", "512",
        "-ub", "256",
        "--reasoning-budget", "0",
    ]
    print(f"Starting llama-server ({MODEL_PATH.name}) for glossary double-check...", flush=True)
    log_path = DATA_DIR / "qwen3_double_check_server.log"
    with open(log_path, "w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        try:
            wait_for_server()
            print("Server ready!\n", flush=True)
            for path in TARGETS:
                res = audit_file(path)
                out_path = path.with_name(path.stem + "_double_check.json")
                out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
                a = res["audit"]
                print(
                    f"{path.name}: {res['elapsed_s']}s (pt={res['prompt_tokens']}, ct={res['completion_tokens']}) | "
                    f"remove={len(a['remove'])}, fixes={len(a['fixes'])}, quarantine_review={len(a['quarantine_review'])} "
                    f"-> {out_path.name}",
                    flush=True,
                )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            print("\nQwen3-4B server stopped.", flush=True)


if __name__ == "__main__":
    main()
