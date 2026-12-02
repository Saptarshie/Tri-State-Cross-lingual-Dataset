"""Audit accepted families against the global-entailment validator.

This is a read-only diagnostic: it never rewrites a family. It reports, per
variant label, which claims no longer match the expected relation under the
current validation prompts. Use it after changing the validator's entailment
standard, before deciding which families need source repair or regeneration.

Example:
    env -u PYTHONPATH .venv/Scripts/python.exe scripts/audit_entailment.py \
        --data-dir data-v5 --label UNSUPPORTED --concurrency 4
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from tristate.config import load_config
from tristate.llm import LlmClient
from tristate.prompts import PromptLibrary
from tristate.schema import Family
from tristate.validate import validate_passage


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="data-v5")
    parser.add_argument("--config", default="configs/default.yaml")
    parser.add_argument("--label", default="UNSUPPORTED", choices=["SUPPORTED", "CONTRADICTED", "UNSUPPORTED"])
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--double", action="store_true", help="require the second validator to agree")
    parser.add_argument(
        "--output",
        default="",
        help="JSON output path; defaults to <data-dir>/reports/global_entailment_<label>.json",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config, {"project": {"output_dir": args.data_dir}})
    prompts = PromptLibrary(cfg.prompts_dir)
    client = LlmClient(cfg, run_id=f"entailment-audit-{args.label.lower()}", prompts=prompts)
    families = sorted(Path(args.data_dir, "families").glob("FAM_*.json"))
    if args.limit:
        families = families[: args.limit]
    if not families:
        print("no families found", file=sys.stderr)
        return 2

    out_path = (
        Path(args.output)
        if args.output
        else Path(args.data_dir, "reports", f"global_entailment_{args.label}.json")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    def check(path: Path) -> dict:
        family = Family.model_validate(json.loads(path.read_text(encoding="utf-8")))
        result = validate_passage(
            client,
            cfg,
            family.claim_set,
            family.variants[args.label].text,
            args.label,
            candidate_id=family.family_id,
            stage=f"audit_global_{args.label.lower()}",
            use_second=args.double, force_second=args.double,
        )
        return {
            "family_id": family.family_id,
            "label": args.label,
            "status": result.status,
            "failures": list(result.failures),
            "prompt_version": result.prompt_version,
            "relations": [
                {
                    "claim_id": rel.claim_id,
                    "relation": rel.relation,
                    "confidence": rel.confidence,
                    "sentence_id": rel.evidence_sentence_id,
                    "rationale": rel.rationale,
                }
                for rel in result.relations
            ],
        }

    print(f"auditing {len(families)} families, label={args.label}, concurrency={args.concurrency}", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futures = {pool.submit(check, p): p for p in families}
        for i, fut in enumerate(as_completed(futures), start=1):
            path = futures[fut]
            try:
                row = fut.result()
            except Exception as exc:  # keep the audit running; report per-family errors
                row = {
                    "family_id": path.stem,
                    "label": args.label,
                    "status": "ERROR",
                    "failures": [f"{type(exc).__name__}: {exc}"],
                    "relations": [],
                }
            results.append(row)
            print(
                f"[{i}/{len(families)}] {row['family_id']} {row['status']} "
                f"{','.join(row['failures'][:2])}",
                file=sys.stderr,
            )

    results.sort(key=lambda row: row["family_id"])
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    failed = [row for row in results if row["status"] != "PASS"]
    print(
        json.dumps(
            {
                "output": str(out_path),
                "families": len(results),
                "passed": len(results) - len(failed),
                "failed": len(failed),
                "errors": sum(1 for row in failed if row["status"] == "ERROR"),
                "failed_ids": [row["family_id"] for row in failed],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
