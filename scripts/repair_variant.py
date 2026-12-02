"""Repair variants that fail the global entailment validator.

Conservative: only the named variant is rewritten; base passage, claim set and
other variants are untouched. A candidate is written back only after the global
validator returns PASS for that label.

The repair loop feeds the independent validator's evidence sentence IDs back to
the editor, which is necessary because lexical mention detection misses
distributed support (e.g. 21-day and 13-day facts in separate sentences).

Examples:
    env -u PYTHONPATH .venv/Scripts/python.exe scripts/repair_variant.py \
        --data-dir data-v5 --label UNSUPPORTED --family FAM_000008 --dry-run
    env -u PYTHONPATH .venv/Scripts/python.exe scripts/repair_variant.py \
        --data-dir data-v5 --label CONTRADICTED --family FAM_000008
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from tristate.config import load_config
from tristate.editor import create_variant
from tristate.llm import LlmClient
from tristate.prompts import PromptLibrary
from tristate.schema import Family
from tristate.spans import sentence_index
from tristate.util import approx_tokens, atomic_write_json, sha256_text
from tristate.validate import evidence_spans_from_relations, validate_passage

LABELS = ("SUPPORTED", "CONTRADICTED", "UNSUPPORTED")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", default="data-v5")
    p.add_argument("--config", default="configs/default.yaml")
    p.add_argument("--label", default="UNSUPPORTED", choices=LABELS)
    p.add_argument("--family", action="append", default=[], help="family id; repeatable; default all")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--max-rounds", type=int, default=3)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--output", default="")
    return p.parse_args()


def feedback_for(label: str, failures: list[str], evidence: set[str]) -> str:
    common = (
        "The previous variant failed the independent global validator. "
        + " ; ".join(failures)
        + f". The validator found the decisive evidence in sentences {sorted(evidence)}. "
        "Facts stated in the passage may be combined; do not rely on a single sentence "
        "containing the claim. "
    )
    if label == "UNSUPPORTED":
        return common + (
            "Remove or defuse those facts in EVERY sentence where they occur, including "
            "facts that combine with them (numbers, dates, entities, and causal or "
            "comparative relations). Do not merely change one number. Keep the passage "
            "coherent, on-topic, and within the allowed length."
        )
    if label == "CONTRADICTED":
        return common + (
            "Replace every mention with the SAME incompatible alternative (entity, number, "
            "date, category, polarity or reversed relation). Do not leave any sentence "
            "stating the original value, and do not merely add a negation. The result must "
            "be internally consistent so the validator does not return UNCERTAIN."
        )
    return common + (
        "Restore the claim's source facts in every mention so the passage consistently "
        "establishes the claim. Do not weaken the facts or introduce an incompatible value."
    )


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config, {"project": {"output_dir": args.data_dir}})
    prompts = PromptLibrary(cfg.prompts_dir)
    client = LlmClient(cfg, run_id=f"repair-{args.label.lower()}-global", prompts=prompts)
    root = Path(args.data_dir)
    paths = sorted((root / "families").glob("FAM_*.json"))
    wanted = set(args.family)
    if wanted:
        paths = [p for p in paths if p.stem in wanted]
    if args.limit:
        paths = paths[: args.limit]
    if not paths:
        print("no families selected", file=sys.stderr)
        return 2

    report: list[dict] = []
    for path in paths:
        family = Family.model_validate(json.loads(path.read_text(encoding="utf-8")))
        current = family.variants[args.label]
        result = validate_passage(
            client, cfg, family.claim_set, current.text, args.label,
            candidate_id=family.family_id, stage=f"repair_{args.label.lower()}_check",
            use_second=True, force_second=True,
        )
        if result.status == "PASS":
            print(f"{family.family_id} {args.label}: already PASS", file=sys.stderr)
            report.append({"family_id": family.family_id, "label": args.label, "status": "ALREADY_PASS"})
            continue

        ref_ids = {
            rel.evidence_sentence_id
            for rel in result.relations
            if rel.relation != "NEUTRAL" and rel.evidence_sentence_id
        }
        # UNCERTAIN findings often have no single evidence sentence, but the
        # rationale names the conflicting sentences. Include those too.
        for rel in result.relations:
            ref_ids.update(re.findall(r"S\d+", rel.rationale or ""))
        refs = sentence_index(family.base_passage.text)
        all_ids = [r.sentence_id for r in refs]
        extras = set(ref_ids)
        for sid in list(ref_ids):
            if sid in all_ids:
                i = all_ids.index(sid)
                extras.update(all_ids[max(0, i - 1): i + 2])

        feedback = feedback_for(args.label, list(result.failures), ref_ids)
        outcome = None
        new_result = result
        round_no = 0
        for round_no in range(1, args.max_rounds + 1):
            print(
                f"{family.family_id} {args.label}: repair round {round_no}, "
                f"evidence={sorted(ref_ids)}",
                file=sys.stderr,
            )
            try:
                outcome = create_variant(
                    client,
                    cfg,
                    args.label,
                    family.base_passage.text,
                    family.claim_set,
                    family.semantic_representation,
                    candidate_id=family.family_id,
                    prior_feedback=feedback,
                    attempts_budget=2,
                    extra_sentence_ids=extras,
                )
            except Exception as exc:
                print(f"{family.family_id}: editor failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                break
            new_result = validate_passage(
                client, cfg, family.claim_set, outcome.text, args.label,
                candidate_id=family.family_id,
                stage=f"repair_{args.label.lower()}_recheck",
                use_second=True, force_second=True,
            )
            if new_result.status == "PASS":
                break
            ref_ids = {
                rel.evidence_sentence_id
                for rel in new_result.relations
                if rel.relation != "NEUTRAL" and rel.evidence_sentence_id
            }
            extras.update(ref_ids)
            feedback = feedback_for(args.label, list(new_result.failures), ref_ids)

        row = {
            "family_id": family.family_id,
            "label": args.label,
            "status": "PASS" if new_result.status == "PASS" and outcome is not None else "FAILED",
            "rounds": round_no,
            "before": list(result.failures),
            "after": list(new_result.failures),
            "evidence": sorted(ref_ids),
            "changed": outcome is not None,
        }
        if outcome is not None and new_result.status == "PASS":
            variant = family.variants[args.label]
            variant.text = outcome.text
            variant.token_count = approx_tokens(outcome.text)
            variant.checksum = sha256_text(outcome.text)
            variant.edit_history = outcome.log
            variant.is_pure_patch = outcome.pure_patch
            variant.relations_by_claim = new_result.relations
            variant.evidence_spans = evidence_spans_from_relations(outcome.text, new_result.relations)
            if args.label == "CONTRADICTED":
                variant.contradiction_spans = evidence_spans_from_relations(
                    outcome.text, new_result.relations
                )
            variant.validation = new_result
            variant.graph_diff = {
                "label": args.label,
                "status": "unavailable",
                "ok": None,
                "misses": [],
                "reason": "repaired after global-entailment audit",
            }
            if not args.dry_run:
                atomic_write_json(path, family.model_dump(mode="json"))
                print(f"{family.family_id}: wrote repaired {args.label}", file=sys.stderr)
        report.append(row)
        print(json.dumps(row, ensure_ascii=False), file=sys.stderr)

    out = Path(args.output) if args.output else root / "reports" / f"repair_{args.label.lower()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "output": str(out),
        "label": args.label,
        "families": len(report),
        "passed": sum(1 for r in report if r["status"] == "PASS"),
        "already": sum(1 for r in report if r["status"] == "ALREADY_PASS"),
        "failed": sum(1 for r in report if r["status"] == "FAILED"),
        "dry_run": args.dry_run,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
