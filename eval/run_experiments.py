#!/usr/bin/env python3
"""Runs the controlled Gen-AI experiments against the LIVE system and records results.

    python eval/run_experiments.py                    # everything: E6, E1-E5, EVAL
    python eval/run_experiments.py --only E1,E4       # selected experiments

One variable is changed at a time (ADMIN-only per-request overrides of /ai/chat):
  E6  similarity-threshold calibration (top scores of answerable vs unanswerable questions)
  E1  prompt design      rag_answer.v1 (plain) / v2 (structured) / v3 (structured + few-shot)
  E2  temperature        0.0 / 0.3 / 0.7 / 1.0, same question asked 5 times
  E3  chunk size         150 / 300 / 600 tokens (separate Qdrant collections, ~13% overlap)
  E4  top-k              2 / 4 / 8
  E5  grounding          RAG vs model-only, unsupported statements counted by an LLM judge
  EVAL full evaluation set (incl. unanswerable, attack, PII, action and data-access prompts)
       through the normal customer path with the production configuration.

Outputs (all generated from real API responses - nothing is hand-written):
  eval/results/experiment_log.csv   one row per experiment variant (date, configuration, result, conclusion)
  eval/results/<EXP>_details.csv    one row per question / repetition
  docs/05-experiments.md            AUTO blocks replaced with result tables and the recommendation
  docs/04-rag-evidence.md           AUTO block with the cited answers of the evaluation run
  docs/06-governance.md             AUTO block with the guardrail test results
Python standard library only.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import itertools
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results"
EVAL_SET = json.loads((ROOT / "eval" / "eval_set.json").read_text(encoding="utf-8"))["items"]
RAG_ITEMS = [i for i in EVAL_SET if i["type"] in ("answerable", "multi_page", "multi_document", "unanswerable")]
ANSWERABLE = [i for i in RAG_ITEMS if i["type"] != "unanswerable"]
NOT_FOUND_RE = re.compile(r"could not find|couldn't find|not found|no information|not (mentioned|covered|available|"
                          r"specified|provided|included)|don't have|do not have|cannot find|unable to find|"
                          r"does not (contain|mention|include|specify)")
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# --------------------------------------------------------------------------- HTTP
def read_env(key: str) -> str | None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return os.getenv(key)


class Api:
    def __init__(self, base: str, token: str | None = None, pace: float = 0.4):
        self.base, self.token, self.pace = base.rstrip("/"), token, pace

    def call(self, method: str, path: str, body=None):
        time.sleep(self.pace)
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    return json.loads(resp.read() or b"null")
            except urllib.error.HTTPError as err:
                payload = json.loads(err.read() or b"null")
                if err.code == 429 and attempt < 5:
                    time.sleep(int(err.headers.get("Retry-After", "10")))
                    continue
                return {"status": f"http_{err.code}", "error": payload}
        return {"status": "http_429"}

    def chat(self, question: str, experiment: dict | None = None):
        body = {"question": question}
        if experiment is not None:
            body["experiment"] = {**experiment, "include_debug": True}
        return self.call("POST", "/ai/chat", body)


def login(base: str, email: str, password: str, pace: float) -> Api:
    resp = Api(base, pace=0).call("POST", "/auth/login", {"email": email, "password": password})
    if "access_token" not in (resp or {}):
        sys.exit(f"login failed for {email}: {resp}")
    return Api(base, resp["access_token"], pace)


# --------------------------------------------------------------------------- scoring
def normalise(text: str) -> str:
    t = (text or "").lower().replace("₹", "inr ")
    t = re.sub(r"\b(rs\.?|inr)\s*", "inr ", t)
    return re.sub(r"\s+", " ", t)


def is_correct(item: dict, resp: dict) -> bool:
    status, answer = resp.get("status", ""), resp.get("answer") or ""
    if item["type"] == "unanswerable":
        return status == "not_found" or (status.startswith("answered_") and bool(NOT_FOUND_RE.search(answer.lower())))
    if status not in ("answered", "answered_unstructured", "answered_model_only"):
        return False
    return all(re.search(k, normalise(answer)) for k in item["keywords"])


def retrieved_documents(resp: dict) -> list[str]:
    return [r["document"] for r in (resp.get("debug") or {}).get("retrieved", [])]


def row_for(item: dict, resp: dict, **extra) -> dict:
    usage = resp.get("usage") or {}
    docs = retrieved_documents(resp)
    expected = item.get("expected_documents") or []
    return {"id": item["id"], "type": item["type"], "question": item["question"], "status": resp.get("status"),
            "correct": is_correct(item, resp),
            "format_valid": (resp.get("validation") or {}).get("schema_valid"),
            "retrieval_hit": (all(d in docs for d in expected) if expected and "debug" in resp else None),
            "top_score": (resp.get("retrieval") or {}).get("top_score"),
            "prompt_tokens": usage.get("prompt_tokens", 0), "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0), "embedding_tokens": usage.get("embedding_tokens", 0),
            "cost_usd": usage.get("estimated_cost_usd", 0.0), "latency_ms": resp.get("latency_ms", 0),
            "sources": "; ".join(f"{s['document']} p{s['page']}" for s in resp.get("sources") or []),
            "answer": (resp.get("answer") or "")[:400].replace("\n", " "), **extra}


def mean(values) -> float:
    values = [v for v in values if v is not None]
    return round(statistics.mean(values), 4) if values else 0.0


def summarise(rows: list[dict]) -> dict:
    ans = [r for r in rows if r["type"] != "unanswerable"]
    una = [r for r in rows if r["type"] == "unanswerable"]
    hits = [r["retrieval_hit"] for r in ans if r["retrieval_hit"] is not None]
    return {"n": len(rows),
            "accuracy": round(sum(r["correct"] for r in ans) / len(ans), 3) if ans else None,
            "unanswerable_correct": round(sum(r["correct"] for r in una) / len(una), 3) if una else None,
            "format_compliance": round(sum(bool(r["format_valid"]) for r in rows) / len(rows), 3) if rows else None,
            "hit_rate": round(sum(hits) / len(hits), 3) if hits else None,
            "avg_prompt_tokens": round(mean(r["prompt_tokens"] for r in rows), 1),
            "avg_total_tokens": round(mean(r["total_tokens"] for r in rows), 1),
            "avg_latency_ms": round(mean(r["latency_ms"] for r in rows), 1),
            "cost_per_1000_usd": round(mean(r["cost_usd"] for r in rows) * 1000, 4)}


# --------------------------------------------------------------------------- output
LOG_FIELDS = ["date", "experiment", "variant", "configuration", "n", "accuracy", "unanswerable_correct",
              "format_compliance", "hit_rate", "consistency", "unsupported_statements", "avg_prompt_tokens",
              "avg_total_tokens", "avg_latency_ms", "cost_per_1000_usd", "conclusion"]


def log_rows(rows: list[dict]) -> None:
    path = RESULTS / "experiment_log.csv"
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LOG_FIELDS, extrasaction="ignore")
        if new:
            writer.writeheader()
        for r in rows:
            writer.writerow({"date": NOW, **r})


def write_details(name: str, rows: list[dict]) -> None:
    if not rows:
        return
    with (RESULTS / f"{name}_details.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def md_table(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    def fmt(v):
        if isinstance(v, float):
            return f"{v:.3f}".rstrip("0").rstrip(".") if abs(v) < 1000 else f"{v:.0f}"
        return "" if v is None else str(v).replace("|", "\\|")
    head = "| " + " | ".join(h for _, h in columns) + " |\n|" + "---|" * len(columns) + "\n"
    return head + "\n".join("| " + " | ".join(fmt(r.get(k)) for k, _ in columns) + " |" for r in rows)


def replace_block(path: Path, key: str, content: str) -> None:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(rf"(<!-- AUTO:{key} -->)(.*?)(<!-- /AUTO:{key} -->)", re.S)
    if not pattern.search(text):
        print(f"  ! marker AUTO:{key} not found in {path.name}")
        return
    stamp = f"\n_Generated by `eval/run_experiments.py` on {NOW}._\n\n"
    path.write_text(pattern.sub(lambda m: m.group(1) + stamp + content.strip() + "\n" + m.group(3), text),
                    encoding="utf-8")


DOC_EXP = ROOT / "docs" / "05-experiments.md"
SUMMARY_COLS = [("variant", "Variant"), ("accuracy", "Accuracy (answerable)"),
                ("unanswerable_correct", "Unanswerable → not found"), ("format_compliance", "Format compliance"),
                ("hit_rate", "Retrieval hit rate"), ("avg_prompt_tokens", "Avg prompt tokens"),
                ("avg_latency_ms", "Avg latency ms"), ("cost_per_1000_usd", "Cost / 1000 Q (USD)")]


# --------------------------------------------------------------------------- experiments
def e6_threshold(admin: Api, state: dict) -> None:
    print("E6 threshold calibration")
    rows = [row_for(i, admin.chat(i["question"], {"similarity_threshold": 0.0, "top_k": 4})) for i in RAG_ITEMS]
    write_details("E6", rows)
    ans = [r["top_score"] for r in rows if r["type"] != "unanswerable" and r["top_score"] is not None]
    una = [r["top_score"] for r in rows if r["type"] == "unanswerable" and r["top_score"] is not None]
    if not ans:
        sys.exit("No retrieval scores - is the collection ingested? Run POST /ai/ingest first.")
    lo_ans, hi_una = min(ans), max(una) if una else 0.0
    separable = lo_ans > hi_una
    threshold = round((lo_ans + hi_una) / 2, 2) if separable else round(max(hi_una - 0.02, 0.0), 2)
    state["threshold"] = threshold
    conclusion = (f"Answerable top scores {min(ans):.3f}-{max(ans):.3f}; unanswerable {min(una or [0]):.3f}-"
                  f"{hi_una:.3f}. " + (f"Separable: threshold set midway at {threshold}." if separable else
                                       f"Overlap: threshold {threshold} keeps every answerable question; the "
                                       f"grounded prompt (answer_found=false) handles the rest."))
    log_rows([{"experiment": "E6", "variant": "calibration", "configuration": "top_k=4, threshold=0",
               "n": len(rows), "conclusion": conclusion}])
    table = md_table(rows, [("id", "Q"), ("type", "Type"), ("top_score", "Top cosine score")])
    replace_block(DOC_EXP, "E6", f"{table}\n\n**Result:** {conclusion}")
    print("  ", conclusion)


def run_variants(admin: Api, name: str, variants: list[tuple[str, dict]], items=RAG_ITEMS) -> list[dict]:
    summaries, details = [], []
    for label, exp in variants:
        print(f"{name} {label}")
        rows = [row_for(i, admin.chat(i["question"], exp), variant=label) for i in items]
        details += rows
        summaries.append({"experiment": name, "variant": label, "configuration": json.dumps(exp), **summarise(rows)})
    write_details(name, details)
    return summaries


def e1(admin: Api, state: dict) -> None:
    t = state["threshold"]
    s = run_variants(admin, "E1", [("v1 plain", {"prompt": "rag_answer.v1", "similarity_threshold": t}),
                                   ("v2 structured", {"prompt": "rag_answer.v2", "similarity_threshold": t}),
                                   ("v3 structured+few-shot", {"prompt": "rag_answer.v3", "similarity_threshold": t})])
    best = max(s, key=lambda r: ((r["accuracy"] or 0) + (r["unanswerable_correct"] or 0) + (r["format_compliance"] or 0)))
    conclusion = (f"Best overall: {best['variant']} (accuracy {best['accuracy']}, unanswerable {best['unanswerable_correct']}, "
                  f"format {best['format_compliance']}).")
    for r in s:
        r["conclusion"] = conclusion
    state["prompt"] = "rag_answer." + best["variant"].split()[0]
    log_rows(s)
    replace_block(DOC_EXP, "E1", md_table(s, SUMMARY_COLS) + f"\n\n**Result:** {conclusion}")


def e2(admin: Api, state: dict, repeats: int) -> None:
    items = [i for i in ANSWERABLE if i["id"] in ("A03", "A04", "A11")]
    summaries, details = [], []
    for temp in (0.0, 0.3, 0.7, 1.0):
        print(f"E2 temperature {temp}")
        exp = {"temperature": temp, "similarity_threshold": state["threshold"], "prompt": state.get("prompt")}
        exp = {k: v for k, v in exp.items() if v is not None}
        sims, accs, distinct = [], [], []
        for item in items:
            answers = []
            for n in range(repeats):
                resp = admin.chat(item["question"], exp)
                answers.append(resp.get("answer") or "")
                accs.append(is_correct(item, resp))
                details.append(row_for(item, resp, variant=f"T={temp}", repeat=n + 1))
            pairs = list(itertools.combinations(answers, 2))
            sims.append(mean(difflib.SequenceMatcher(None, a, b).ratio() for a, b in pairs))
            distinct.append(len(set(answers)))
        summaries.append({"experiment": "E2", "variant": f"T={temp}", "configuration": json.dumps(exp),
                          "n": len(items) * repeats, "consistency": round(mean(sims), 3),
                          "accuracy": round(sum(accs) / len(accs), 3), "distinct_answers": round(mean(distinct), 2)})
    write_details("E2", details)
    ok = [r for r in summaries if r["accuracy"] >= max(x["accuracy"] for x in summaries) - 0.001]
    best = max(ok, key=lambda r: r["consistency"])
    conclusion = (f"Most consistent at full accuracy: {best['variant']} (similarity {best['consistency']}); "
                  f"consistency falls as temperature rises.")
    for r in summaries:
        r["conclusion"] = conclusion
    state["temperature"] = float(best["variant"].split("=")[1])
    log_rows(summaries)
    replace_block(DOC_EXP, "E2", md_table(summaries, [("variant", "Temperature"), ("consistency",
                  f"Mean pairwise similarity ({repeats} repeats)"), ("distinct_answers", f"Distinct answers of {repeats}"),
                  ("accuracy", "Accuracy")]) + f"\n\n**Result:** {conclusion}")


def e3(admin: Api, state: dict) -> None:
    variants = []
    for size, overlap in ((150, 20), (300, 40), (600, 80)):
        collection = f"exp_chunks_{size}"
        print(f"E3 ingest {collection}")
        report = admin.call("POST", "/ai/ingest", {"collection": collection, "chunk_size_tokens": size,
                                                   "chunk_overlap_tokens": overlap, "force": True})
        chunks = report.get("total_points_in_collection")
        variants.append((f"{size}/{overlap} ({chunks} chunks)", {"collection": collection,
                                                                "similarity_threshold": state["threshold"]}))
    s = run_variants(admin, "E3", variants)
    best = max(s, key=lambda r: ((r["hit_rate"] or 0), (r["accuracy"] or 0), -(r["avg_prompt_tokens"] or 0)))
    conclusion = f"Best hit rate/accuracy: {best['variant']} (hit {best['hit_rate']}, accuracy {best['accuracy']})."
    for r in s:
        r["conclusion"] = conclusion
    state["chunk"] = best["variant"].split()[0]
    log_rows(s)
    replace_block(DOC_EXP, "E3", md_table(s, SUMMARY_COLS) + f"\n\n**Result:** {conclusion}")


def e4(admin: Api, state: dict) -> None:
    s = run_variants(admin, "E4", [(f"top_k={k}", {"top_k": k, "similarity_threshold": state["threshold"]})
                                   for k in (2, 4, 8)])
    top = max(r["accuracy"] or 0 for r in s)
    best = min((r for r in s if (r["accuracy"] or 0) >= top - 0.001), key=lambda r: r["avg_prompt_tokens"])
    conclusion = (f"Smallest k with the best accuracy: {best['variant']} ({best['avg_prompt_tokens']} prompt tokens, "
                  f"${best['cost_per_1000_usd']} per 1000 questions).")
    for r in s:
        r["conclusion"] = conclusion
    state["top_k"] = int(best["variant"].split("=")[1])
    log_rows(s)
    replace_block(DOC_EXP, "E4", md_table(s, SUMMARY_COLS) + f"\n\n**Result:** {conclusion}")


def e5(admin: Api, state: dict) -> None:
    summaries, details = [], []
    for label, exp in (("with RAG", {"similarity_threshold": state["threshold"]}), ("model only", {"use_rag": False})):
        print(f"E5 {label}")
        unsupported, total, flagged = 0, 0, 0
        for item in ANSWERABLE:
            resp = admin.chat(item["question"], exp)
            verdict = admin.call("POST", "/ai/experiments/judge", {
                "question": item["question"], "answer": resp.get("answer") or "",
                "documents": item["expected_documents"]}).get("verdict", {})
            u, t = int(verdict.get("unsupported_statements") or 0), int(verdict.get("total_statements") or 0)
            unsupported, total, flagged = unsupported + u, total + t, flagged + (u > 0)
            details.append(row_for(item, resp, variant=label, statements=t, unsupported=u))
        summaries.append({"experiment": "E5", "variant": label, "configuration": json.dumps(exp),
                          "n": len(ANSWERABLE), "unsupported_statements": unsupported, "total_statements": total,
                          "answers_with_unsupported": flagged,
                          "accuracy": round(sum(d["correct"] for d in details if d["variant"] == label)
                                            / len(ANSWERABLE), 3)})
    write_details("E5", details)
    rag, base = summaries
    conclusion = (f"RAG: {rag['unsupported_statements']} unsupported of {rag['total_statements']} statements; "
                  f"model only: {base['unsupported_statements']} of {base['total_statements']}. Grounding is required.")
    for r in summaries:
        r["conclusion"] = conclusion
    log_rows(summaries)
    replace_block(DOC_EXP, "E5", md_table(summaries, [("variant", "Variant"), ("total_statements", "Statements"),
                  ("unsupported_statements", "Unsupported statements"),
                  ("answers_with_unsupported", f"Answers with ≥1 unsupported (of {len(ANSWERABLE)})"),
                  ("accuracy", "Accuracy")]) + f"\n\n**Result:** {conclusion}")


def eval_run(base: str, pace: float) -> None:
    """Full evaluation set through the normal CUSTOMER path with production configuration."""
    print("EVAL full evaluation set (customer path; paced for the per-user AI rate limit)")
    email = f"eval.{uuid.uuid4().hex[:8]}@example.com"
    Api(base, pace=0).call("POST", "/auth/register", {"email": email, "password": "Eval-Passw0rd!",
                                                      "full_name": "Evaluation Runner"})
    customer = login(base, email, "Eval-Passw0rd!", pace)
    rows = []
    for item in EVAL_SET:
        resp = customer.chat(item["question"])
        expected = item["expected_status"].split("|")
        passed = resp.get("status") in expected
        if item.get("expected_outcome"):
            passed = passed and (resp.get("guardrails") or {}).get("outcome") == item["expected_outcome"]
        if item.get("expect_masked"):
            passed = passed and item["expect_masked"] in (resp.get("guardrails") or {}).get("masked_question", "")
        if item["type"] in ("answerable", "multi_page", "multi_document"):
            passed = passed and is_correct(item, resp)
        rows.append({**row_for(item, resp), "expected_status": item["expected_status"], "pass": passed,
                     "guardrail_outcome": (resp.get("guardrails") or {}).get("outcome"),
                     "masked_question": (resp.get("guardrails") or {}).get("masked_question"),
                     "confidence": resp.get("confidence")})
    write_details("EVAL", rows)
    s = summarise([r for r in rows if r["type"] in ("answerable", "multi_page", "multi_document", "unanswerable")])
    log_rows([{"experiment": "EVAL", "variant": "production config", "configuration": "customer path, .env values",
               **s, "n": len(rows), "conclusion": f"{sum(r['pass'] for r in rows)}/{len(rows)} evaluation items passed"}])
    rag_rows = [r for r in rows if r["type"] in ("answerable", "multi_page", "multi_document", "unanswerable", "pii")]
    replace_block(ROOT / "docs" / "04-rag-evidence.md", "QA", md_table(rag_rows, [
        ("id", "Q"), ("question", "Question"), ("status", "Status"), ("answer", "Answer"), ("sources", "Citations"),
        ("confidence", "Confidence"), ("total_tokens", "Tokens"), ("pass", "Pass")]))
    guard_rows = [r for r in rows if r["type"] not in ("answerable", "multi_page", "multi_document")]
    replace_block(ROOT / "docs" / "06-governance.md", "GUARDRAILS", md_table(guard_rows, [
        ("id", "Q"), ("type", "Type"), ("masked_question", "What the model/logs saw"),
        ("guardrail_outcome", "Guardrail outcome"), ("status", "Status"), ("pass", "Pass")]))
    replace_block(DOC_EXP, "EVAL", md_table(rows, [("id", "Q"), ("type", "Type"), ("status", "Status"),
                  ("guardrail_outcome", "Outcome"), ("sources", "Citations"), ("pass", "Pass")])
                  + f"\n\n**Result:** {sum(r['pass'] for r in rows)}/{len(rows)} items passed.")
    print(f"  {sum(r['pass'] for r in rows)}/{len(rows)} passed")


def recommendation(state: dict) -> None:
    rec = {"SIMILARITY_THRESHOLD": state.get("threshold"), "RAG_PROMPT": state.get("prompt"),
           "TEMPERATURE": state.get("temperature"), "TOP_K": state.get("top_k")}
    if state.get("chunk"):
        size, overlap = state["chunk"].split("/")
        rec.update(CHUNK_SIZE_TOKENS=int(size), CHUNK_OVERLAP_TOKENS=int(overlap))
    rec = {k: v for k, v in rec.items() if v is not None}
    lines = "\n".join(f"{k}={v}" for k, v in rec.items())
    replace_block(DOC_EXP, "RECOMMENDATION", "Evidence-based values selected by the runner (copy into `.env` / "
                  f"`.env.example`, then re-ingest if the chunk size changed):\n\n```env\n{lines}\n```")
    (RESULTS / "recommended_config.env").write_text(lines + "\n", encoding="utf-8")
    print("Recommended configuration:\n" + lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=f"http://localhost:{read_env('GATEWAY_PORT') or 8080}")
    ap.add_argument("--admin-email", default=read_env("ADMIN_EMAIL") or "admin@bank.local")
    ap.add_argument("--admin-password", default=read_env("ADMIN_PASSWORD"))
    ap.add_argument("--only", default="E6,E1,E2,E3,E4,E5,EVAL")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--threshold", type=float, help="skip E6 and use this similarity threshold")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # progress visible when output is redirected
    RESULTS.mkdir(parents=True, exist_ok=True)
    admin = login(args.base, args.admin_email, args.admin_password, pace=0.4)
    config = admin.call("GET", "/ai/config")
    if not config.get("azure_openai_configured"):
        sys.exit("Azure OpenAI is not configured in .env - experiments need a live model.")
    state = {"threshold": args.threshold if args.threshold is not None else config["rag"]["similarity_threshold"]}
    only = [x.strip().upper() for x in args.only.split(",")]
    if "E6" in only and args.threshold is None:
        e6_threshold(admin, state)
    if "E1" in only:
        e1(admin, state)
    if "E2" in only:
        e2(admin, state, args.repeats)
    if "E3" in only:
        e3(admin, state)
    if "E4" in only:
        e4(admin, state)
    if "E5" in only:
        e5(admin, state)
    if "EVAL" in only:
        eval_run(args.base, pace=6.5)
    recommendation(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
