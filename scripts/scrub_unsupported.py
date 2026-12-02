"""Deterministic fallback for UNSUPPORTED variants that a local editor cannot neutralize.

This removes the sentences that an independent global validator identifies as
supporting a claim, plus the claim's required lexical mentions. It is a last
resort for distractor passages: the result is audited again and written only on
a double-validator PASS. It never touches the base passage, claim set or other
variants.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from tristate.config import load_config
from tristate.editor import claim_mentions
from tristate.llm import LlmClient
from tristate.prompts import PromptLibrary
from tristate.schema import EditLog, Family
from tristate.spans import sentence_index
from tristate.util import approx_tokens, atomic_write_json, sha256_text
from tristate.validate import evidence_spans_from_relations, validate_passage


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", default="data-v5")
    p.add_argument("--config", default="configs/default.yaml")
    p.add_argument("--family", action="append", default=[])
    p.add_argument("--max-rounds", type=int, default=4)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--output", default="")
    return p.parse_args()


def _remove_sentences(text: str, sentence_ids: set[str]) -> tuple[str, list[str]]:
    refs = sentence_index(text)
    drop = [r for r in refs if r.sentence_id in sentence_ids]
    if not drop:
        return text, []
    out = text
    for ref in sorted(drop, key=lambda r: r.start_char, reverse=True):
        out = out[: ref.start_char] + out[ref.end_char:]
    # Collapse whitespace introduced at deletion boundaries but keep paragraphs.
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, [r.sentence_id for r in drop]


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config, {"project": {"output_dir": args.data_dir}})
    client = LlmClient(cfg, run_id="scrub-unsupported", prompts=PromptLibrary(cfg.prompts_dir))
    root = Path(args.data_dir)
    paths = sorted((root / "families").glob("FAM_*.json"))
    wanted = set(args.family)
    if wanted:
        paths = [p for p in paths if p.stem in wanted]
    if not paths:
        print("no families selected", file=sys.stderr)
        return 2

    report: list[dict] = []
    for path in paths:
        family = Family.model_validate(json.loads(path.read_text(encoding="utf-8")))
        variant = family.variants["UNSUPPORTED"]
        original = variant.text
        current = original
        result = validate_passage(
            client, cfg, family.claim_set, current, "UNSUPPORTED",
            candidate_id=family.family_id, stage="scrub_unsupported_check",
            use_second=True, force_second=True,
        )
        initial_failures = list(result.failures)
        dropped: list[str] = []
        round_no = 0
        for round_no in range(1, args.max_rounds + 1):
            if result.status == "PASS":
                break
            ref_ids = {
                rel.evidence_sentence_id
                for rel in result.relations
                if rel.relation != "NEUTRAL" and rel.evidence_sentence_id
            }
            for rel in result.relations:
                ref_ids.update(re.findall(r"S\d+", rel.rationale or ""))
            for claim in family.claim_set:
                if any(
                    rel.claim_id == claim.claim_id and rel.relation != "NEUTRAL"
                    for rel in result.relations
                ):
                    ref_ids.update(m["sentence_id"] for m in claim_mentions(current, claim))
            current, removed = _remove_sentences(current, ref_ids)
            dropped.extend(removed)
            if not removed:
                break
            result = validate_passage(
                client, cfg, family.claim_set, current, "UNSUPPORTED",
                candidate_id=family.family_id, stage="scrub_unsupported_recheck",
                use_second=True, force_second=True,
            )

        row = {
            "family_id": family.family_id,
            "label": "UNSUPPORTED",
            "status": "PASS" if result.status == "PASS" else "FAILED",
            "rounds": round_no,
            "dropped_sentences": sorted(set(dropped)),
            "before": initial_failures,
            "after": list(result.failures),
            "changed": current != original,
        }
        if result.status == "PASS" and current != original:
            variant.text = current
            variant.token_count = approx_tokens(current)
            variant.checksum = sha256_text(current)
            variant.edit_history = EditLog(
                entries=[],
                is_pure_patch=False,
                base_checksum=sha256_text(original),
                result_checksum=sha256_text(current),
                unified_diff="",
                attempts=round_no,
                notes=["deterministic_sentence_scrub"],
            )
            variant.relations_by_claim = result.relations
            variant.evidence_spans = evidence_spans_from_relations(current, result.relations)
            variant.validation = result
            variant.graph_diff = {
                "label": "UNSUPPORTED",
                "status": "unavailable",
                "ok": None,
                "misses": [],
                "reason": "scrubbed after global-entailment audit",
            }
            if not args.dry_run:
                atomic_write_json(path, family.model_dump(mode="json"))
                print(f"{family.family_id}: wrote scrubbed UNSUPPORTED", file=sys.stderr)
        report.append(row)
        print(json.dumps(row, ensure_ascii=False), file=sys.stderr)

    out = Path(args.output) if args.output else root / "reports" / "scrub_unsupported.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "output": str(out),
        "families": len(report),
        "passed": sum(1 for r in report if r["status"] == "PASS"),
        "failed": sum(1 for r in report if r["status"] == "FAILED"),
        "dry_run": args.dry_run,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
