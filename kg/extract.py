#!/usr/bin/env python3
"""Extract one knowledge graph per memory from the LifeOS dataset (Azure OpenAI).

One API call per memory, exactly as the system prompt specifies ("convert ONE
natural language memory"). Results are appended to a JSONL cache, so the run is
resumable and failures can be retried on their own.

Setup:
    pip install -r kg/requirements.txt
    export AZURE_OPENAI_ENDPOINT="https://<resource>.openai.azure.com"
    export AZURE_OPENAI_API_KEY="..."
    export AZURE_OPENAI_DEPLOYMENT="gpt-4.1"      # your *deployment* name

Usage:
    python kg/extract.py --limit 50      # smoke-test on the first 50 memories
    python kg/extract.py                 # full corpus, resumes where it left off
    python kg/extract.py --retry-errors  # re-run only the ones that failed
    python kg/extract.py --estimate      # token/cost projection, no API calls

The only provider-specific code is `make_client()` and `call_model()`; merge.py
and to_neo4j.py never see the LLM.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema  # noqa: E402

HERE = Path(__file__).resolve().parent
DEFAULT_DATASET = HERE.parent / "lifeos_dataset.txt"
DEFAULT_OUT = HERE / "out" / "extractions.jsonl"
BASE_PROMPT = (HERE / "system_prompt.txt").read_text()
ADDENDUM = (HERE / "prompt_addendum.txt").read_text()
SYSTEM_PROMPT = BASE_PROMPT  # replaced in main() when --addendum is passed

# Structured Outputs needs 2024-08-01-preview or later; this is a GA version
# that supports it.
DEFAULT_API_VERSION = "2024-10-21"

# USD per 1M tokens (input, output). Azure list prices move — override with
# --price-in / --price-out for a real number.
PRICES = {
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
}


# --- provider boundary -------------------------------------------------------

def make_client(timeout: float, max_retries: int):
    """Azure OpenAI client. Swap this function to change providers."""
    try:
        from openai import AzureOpenAI
    except ImportError:
        raise SystemExit("pip install openai  # see kg/requirements.txt")

    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    if not endpoint:
        raise SystemExit("set AZURE_OPENAI_ENDPOINT (https://<resource>.openai.azure.com)")

    api_version = os.environ.get("AZURE_OPENAI_API_VERSION", DEFAULT_API_VERSION)
    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    if api_key:
        return AzureOpenAI(azure_endpoint=endpoint, api_key=api_key,
                           api_version=api_version, timeout=timeout,
                           max_retries=max_retries)

    # No key: fall back to Entra ID (managed identity / az login).
    try:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
    except ImportError:
        raise SystemExit(
            "set AZURE_OPENAI_API_KEY, or pip install azure-identity to use Entra ID"
        )
    provider = get_bearer_token_provider(
        DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
    )
    return AzureOpenAI(azure_endpoint=endpoint, azure_ad_token_provider=provider,
                       api_version=api_version, timeout=timeout,
                       max_retries=max_retries)


def call_model(client, deployment: str, memory_text: str, response_format: str,
               max_tokens: int, temperature: float | None):
    """One extraction request. Returns (raw_text, usage_dict, finish_reason)."""
    if response_format == "json_schema":
        fmt = {
            "type": "json_schema",
            "json_schema": {
                "name": "memory_knowledge_graph",
                "strict": True,
                "schema": schema.json_schema(strict=True),
            },
        }
    else:  # json_object: model free-forms the JSON, our validator is the guard
        fmt = {"type": "json_object"}

    kwargs = dict(
        model=deployment,  # on Azure this is the deployment name
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": memory_text},
        ],
        response_format=fmt,
        max_tokens=max_tokens,
    )
    if temperature is not None:
        # Reasoning deployments (o-series, gpt-5) reject temperature; pass
        # --temperature -1 to omit it.
        kwargs["temperature"] = temperature

    response = client.chat.completions.create(**kwargs)
    choice = response.choices[0]
    usage = response.usage
    details = getattr(usage, "prompt_tokens_details", None)
    return (
        choice.message.content or "",
        {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "cached_tokens": getattr(details, "cached_tokens", 0) or 0,
        },
        choice.finish_reason,
    )


# --- driver ------------------------------------------------------------------

def load_memories(path: Path) -> list[dict]:
    """One non-empty line == one memory. Line number is the stable id."""
    memories = []
    for lineno, raw in enumerate(path.read_text().splitlines(), start=1):
        text = raw.strip()
        if text:
            memories.append({"memory_id": f"m{lineno:05d}", "line": lineno, "text": text})
    return memories


def load_done(path: Path) -> set[str]:
    if not path.exists():
        return set()
    done = set()
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not rec.get("error"):
            done.add(rec["memory_id"])
    return done


def extract_one(client, memory: dict, args) -> dict:
    """Send one memory, validate the response, return a cache record."""
    started = time.monotonic()
    raw, usage, finish = call_model(
        client, args.deployment, memory["text"], args.response_format,
        args.max_tokens, args.temperature,
    )
    base = {**memory, "model": args.deployment,
            "elapsed_s": round(time.monotonic() - started, 2), "usage": usage}

    if finish == "length":
        return {**base, "error": "truncated",
                "detail": f"finish_reason=length; raise --max-tokens above {args.max_tokens}"}
    if finish == "content_filter":
        return {**base, "error": "content_filter",
                "detail": "Azure content filter blocked the response"}

    try:
        payload = schema.normalize_payload(json.loads(raw))
    except json.JSONDecodeError as exc:
        return {**base, "error": "invalid_json", "detail": str(exc), "raw": raw[:2000]}

    try:
        warnings = schema.validate(payload, memory["text"])
    except schema.ValidationError as exc:
        return {**base, "error": "invalid_schema", "detail": str(exc), "raw": raw[:2000]}

    return {**base, "entities": payload["entities"],
            "relationships": payload["relationships"], "warnings": warnings}


def estimate(memories: list[dict], args) -> None:
    """Token/cost projection. Uses tiktoken when available, else ~4 chars/token."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("o200k_base")
        count = lambda s: len(enc.encode(s))  # noqa: E731
        basis = "tiktoken o200k_base"
    except ImportError:
        count = lambda s: max(1, len(s) // 4)  # noqa: E731
        basis = "~4 chars/token (pip install tiktoken for exact counts)"

    system_tokens = count(SYSTEM_PROMPT)
    text_tokens = sum(count(m["text"]) for m in memories)
    n = len(memories)
    prompt_tokens = (system_tokens + 12) * n + text_tokens
    out_tokens = 450 * n  # observed order of magnitude for this schema

    in_rate, out_rate = PRICES.get(args.deployment, (2.00, 8.00))
    if args.price_in is not None:
        in_rate = args.price_in
    if args.price_out is not None:
        out_rate = args.price_out

    print(f"deployment        {args.deployment}")
    print(f"memories          {n}")
    print(f"token basis       {basis}")
    print(f"system prompt     {system_tokens} tokens, resent on every call")
    print(f"prompt tokens     ~{prompt_tokens:,}")
    print(f"output tokens     ~{out_tokens:,} (assumes ~450/memory)")
    print(f"est. cost         ~${(prompt_tokens * in_rate + out_tokens * out_rate) / 1e6:,.2f}"
          f"  (at ${in_rate}/${out_rate} per 1M)")
    if system_tokens < 1024:
        print("\nnote: Azure prompt caching only kicks in above 1024 prompt tokens, and "
              f"this prompt is {system_tokens}. The discount likely will not apply.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--deployment",
                    default=os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1"),
                    help="Azure deployment name (not the base model name)")
    ap.add_argument("--response-format", choices=["json_schema", "json_object"],
                    default="json_schema",
                    help="json_schema = Structured Outputs (recommended: the allowed "
                         "type lists become decode-time constraints). json_object for "
                         "deployments/API versions without it.")
    ap.add_argument("--temperature", type=float, default=0.0,
                    help="pass -1 to omit (reasoning deployments reject it)")
    ap.add_argument("--max-tokens", type=int, default=4000)
    ap.add_argument("--workers", type=int, default=8,
                    help="keep at or below what your Azure TPM quota tolerates")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--limit", type=int, help="only the first N pending memories")
    ap.add_argument("--retry-errors", action="store_true",
                    help="also re-run memories whose cached record is an error")
    ap.add_argument("--estimate", action="store_true", help="project cost and exit")
    ap.add_argument("--price-in", type=float, help="USD per 1M prompt tokens")
    ap.add_argument("--price-out", type=float, help="USD per 1M completion tokens")
    ap.add_argument("--addendum", action="store_true",
                    help="append prompt_addendum.txt (rules 16-20) to the system "
                         "prompt: pins the first-person author to a single 'Me' node, "
                         "keeps amounts as properties, and bounds DATE entities. "
                         "Strongly recommended for cross-memory consistency.")
    args = ap.parse_args()
    if args.temperature is not None and args.temperature < 0:
        args.temperature = None

    global SYSTEM_PROMPT
    if args.addendum:
        SYSTEM_PROMPT = BASE_PROMPT.rstrip() + "\n" + ADDENDUM

    memories = load_memories(args.dataset)
    if not memories:
        print(f"no memories found in {args.dataset}", file=sys.stderr)
        return 1

    if args.estimate:
        estimate(memories[: args.limit] if args.limit else memories, args)
        return 0

    done = set() if args.retry_errors else load_done(args.out)
    pending = [m for m in memories if m["memory_id"] not in done]
    if args.limit:
        pending = pending[: args.limit]

    print(f"{len(memories)} memories, {len(done)} already extracted, "
          f"{len(pending)} to do on {args.deployment} "
          f"({args.response_format})", file=sys.stderr)
    if not pending:
        return 0

    client = make_client(args.timeout, max_retries=4)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_lock = threading.Lock()
    counters = {"ok": 0, "err": 0, "warn": 0, "in": 0, "out": 0, "cached": 0}

    def run(memory: dict) -> dict:
        import openai
        last: Exception | None = None
        for attempt in range(4):
            try:
                return extract_one(client, memory, args)
            except openai.RateLimitError as exc:
                # Azure sends Retry-After on 429; honour it when present.
                last = exc
                wait = 2 ** attempt * 5
                hdrs = getattr(getattr(exc, "response", None), "headers", {}) or {}
                try:
                    wait = max(wait, int(hdrs.get("retry-after", 0)))
                except (TypeError, ValueError):
                    pass
                time.sleep(wait)
            except (openai.APIConnectionError, openai.APITimeoutError,
                    openai.InternalServerError) as exc:
                last = exc
                time.sleep(2 ** attempt)
            except openai.BadRequestError as exc:  # bad schema / filtered prompt
                return {**memory, "error": "bad_request", "detail": str(exc)[:500]}
            except openai.APIStatusError as exc:
                return {**memory, "error": "api_error",
                        "detail": f"{exc.status_code}: {str(exc)[:400]}"}
        return {**memory, "error": "exhausted_retries", "detail": str(last)[:400]}

    with args.out.open("a") as fh, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(run, m) for m in pending]
        for i, future in enumerate(as_completed(futures), start=1):
            record = future.result()
            with write_lock:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                if record.get("error"):
                    counters["err"] += 1
                    print(f"  ! {record['memory_id']} {record['error']}: "
                          f"{str(record.get('detail'))[:160]}", file=sys.stderr)
                else:
                    counters["ok"] += 1
                    counters["warn"] += 1 if record["warnings"] else 0
                    counters["in"] += record["usage"]["prompt_tokens"]
                    counters["out"] += record["usage"]["completion_tokens"]
                    counters["cached"] += record["usage"]["cached_tokens"]
                if i % 50 == 0 or i == len(pending):
                    print(f"  {i}/{len(pending)}  ok={counters['ok']} "
                          f"err={counters['err']}", file=sys.stderr)

    print(f"\ndone: {counters['ok']} ok, {counters['err']} errors, "
          f"{counters['warn']} with warnings", file=sys.stderr)
    print(f"tokens: {counters['in']:,} prompt ({counters['cached']:,} cached), "
          f"{counters['out']:,} completion", file=sys.stderr)
    if counters["err"]:
        print("re-run failures only:  python kg/extract.py --retry-errors", file=sys.stderr)
    return 1 if counters["err"] and not counters["ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
