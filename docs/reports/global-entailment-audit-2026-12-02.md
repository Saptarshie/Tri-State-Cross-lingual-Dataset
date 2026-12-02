# Global-entailment audit of the English `data-v5` families

Date: 2026-12-02
Scope: all 100 accepted English families in `data-v5/families/FAM_*.json`
Validator: `prompts/validate.md` v1.2.0 (global entailment; facts may be
combined when they are stated in the passage)
Check: `UNSUPPORTED` variants only
Raw output: `data-v5/reports/global_entailment_UNSUPPORTED.json`

## Why this audit exists

The earlier validator used a local-evidence rule: a claim was `ENTAILED` only
if one sentence (or an immediately adjacent paraphrase) stated its entities,
relation and value; separate facts could not be chained. That rule was used to
label a passage `NEUTRAL` when the support was distributed across sentences.

That is not the dataset's definition. `docs/objective.md` requires that the
passage "entails or sufficiently establishes" the claim. Real entailment and
normal NLI models combine facts stated in the same passage. The local rule was
therefore masking an UNSUPPORTED construction defect: an `UNSUPPORTED` variant
could still contain the distributed evidence needed to establish a claim, while
being labelled neutral by the validator.

The validator now uses global entailment. This audit measures the damage.

## Result

All 100 families were audited under the same global validator.

| Variant | Pass | Fail |
|---|---:|---:|
| SUPPORTED | 100 | 0 |
| CONTRADICTED | 89 | 11 |
| UNSUPPORTED | 49 | **51** |
| **Any variant failing** | **46 clean families** | **54 invalid families** |

The failures overlap: 43 families fail only UNSUPPORTED, 3 fail only
CONTRADICTED, and 8 fail both. There are 63 claim-level findings in the
UNSUPPORTED audit (62 `ENTAILED`, 1 `CONTRADICTED`) plus 11 CONTRADICTED-variant
failures, mostly `UNCERTAIN` caused by one mention contradicting the claim while
another still asserts the source value.

Distribution of failing UNSUPPORTED families by number of leaked claims:

| Leaked claims | Families |
|---:|---:|
| 1 | 40 |
| 2 | 10 |
| 3 | 1 |

About half of the accepted English UNSUPPORTED variants are invalid under the
dataset's own semantic definition, and the contradiction gate has a smaller but
real defect. The SUPPORTED variants are clean.

## Representative failures

### `FAM_000008` — C1 and C4

- C1: the claim is a 43 percent reduction. The variant has 1.42 and 0.81
  defect-density figures; `(1.42 - 0.81) / 1.42 ≈ 43%`. The validator can now
  compute the relation from the passage.
- C4: the variant has an eight-day/38 percent reduction and separately gives
  the 13-day onboarding median versus the 21-day baseline. Together they state
  the claim.

Both labels were previously `NEUTRAL` only because the facts were not in one
sentence.

### Other examples

- `FAM_000001` C1
- `FAM_000002` C3
- `FAM_000003` C4
- `FAM_000006` C1
- `FAM_000009` C1
- `FAM_000043` C1 was observed as `CONTRADICTED` rather than neutral.

The full per-family findings, including the validator's evidence sentence and
rationale, are in the raw JSON.

## Consequence for the dataset

The `v1-100` export was accepted under the old local-evidence rule. Under the
objective's global entailment definition it is **not releasable as a clean
tri-state dataset**: 51 families have at least one claim that is actually
entailed by the supposedly neutral document.

The base passages, claim sets and SUPPORTED/CONTRADICTED variants are not
implicated by this audit. The defect is concentrated in the construction of the
UNSUPPORTED variant and in the old validator criterion.

## Repair options

1. **Regenerate the disputed UNSUPPORTED variants (recommended).**
   Keep the base passage and claim set. Re-plan the neutral edit with the
   global validator in the loop, explicitly adding the evidence sentences named
   by the validator to the editor's visible set. Revalidate all three labels;
   accept only families whose global vectors match. Re-export as a new version.
2. **Discard and regenerate affected families from new candidates.**
   Cleaner for audit provenance, but throws away valid base passages and claim
   sets and is more expensive.
3. **Redefine the dataset as single-span evidence.**
   Not compatible with `docs/objective.md`; it would train a lexical evidence
   matcher rather than contextual entailment.

Option 1 is the least destructive and preserves the fixed claim sets. Until a
repair run and a fresh audit complete, `v1-100` should be treated as superseded
for release purposes.

## Repair execution

The source families are preserved verbatim in
`data-v5/reports/families-before-global-repair/` (100 files) before any change.

Repair uses `scripts/repair_variant.py`:

- it validates the current variant first;
- it feeds the independent validator's evidence sentence IDs and its rationale
  sentences back to the editor;
- it rewrites only the failing variant;
- it writes the family back only when the global validator returns `PASS`;
- otherwise the original family remains untouched and the failure is reported.

`FAM_000008` was repaired as the pilot: UNSUPPORTED passed on the first repair
round, CONTRADICTED passed on the first repair round after the validator's
`S107`/`S109`/`S122` rationale was included. All three variants then validated
`PASS`.

The remaining 53 affected families are being repaired in four concurrent
batches. Results will be recorded in `data-v5/reports/repair_*.json`; a fresh
full audit is required before any `v1-100` replacement export.

## Reproduce

```bash
env -u PYTHONPATH .venv/Scripts/python.exe scripts/audit_entailment.py \
  --data-dir data-v5 --label UNSUPPORTED --concurrency 6
```
