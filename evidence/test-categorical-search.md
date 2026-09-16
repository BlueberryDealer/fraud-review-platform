# Native categorical XGBoost verification

## Objective

Compare pooled and unpooled native categorical XGBoost with the verified
one-hot V2 model. Preserve training-only preprocessing, chronological
partitions and the fixed 1% review budget.

## Reproduction

Run from the repository root using the analytics environment:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_train_categorical_search.py -v
.\.venv\Scripts\python.exe analytics/train_categorical_search.py
$LASTEXITCODE
```

The experiment requires the source CSVs and the preceding audit, model-search
and promotion artifacts. Existing experiment output directories are protected;
a repeat experiment requires a new output directory and report path.

## Expected outcomes

Tests check category pooling, frozen vocabularies, leading-zero preservation,
unseen-category handling, numeric preprocessing parity, iterator reset,
training-only fitting, saved-model reload equality and selected failure paths.

The full experiment must reproduce V2's validation metrics before comparing
the new candidates. Neither native candidate replaces the scoring bundle.

## Actual execution

Windows execution recorded on 14 September 2026:

- Synthetic tests: 11 passed in 2.899 seconds.
- Full categorical comparison: PASS.
- Native pooled reload equality: PASS across 88,581 validation rows.
- Held-out test performance: not evaluated.

| Validation metric | V2 | Native pooled | Native unpooled |
| --- | ---: | ---: | ---: |
| Average precision | 0.567103 | 0.603663 | 0.602894 |
| ROC-AUC | 0.910183 | 0.923122 | 0.922175 |
| Review cases | 886 | 886 | 886 |
| Labelled fraud caught | 803 | 822 | 821 |
| Labelled non-fraud alerted | 83 | 64 | 65 |

Native pooled was selected by validation average precision.

Its recorded matrix construction took 34.27 seconds, fitting took
199.56 seconds, and validation encoding plus prediction took 5.02 seconds.
It used 755 encoded inputs and completed 600 boosting rounds.

## Interpretation and limitations

Native categorical handling improved the measured validation results.
Removing category pooling did not improve these results under the tested
configuration. The small pooled-versus-unpooled difference is descriptive,
not a claim of statistical significance.

Both native candidates map unseen categories to missing values. V2 can map
them to a fitted infrequent group, so comparisons with V2 include this
difference in unseen-value handling.

Numeric transformations, imputation, scaling and missingness indicators
remain unchanged. No resampling, class weighting, early stopping or
probability calibration was introduced.

The same validation period has supported multiple model-selection
experiments. These are exploratory selection results, not independent
held-out confirmation.

Batching does not establish peak memory use. Validation prediction timings
are not cloud service latency measurements. The native models are research
artifacts and require compatible preprocessing and runtime verification
before application use.

## Evidence

- Implementation: `analytics/train_categorical_search.py`
- Tests: `tests/test_train_categorical_search.py`
- Full-run report: `evidence/categorical-search.json`
- Research artifacts: `data/processed/categorical-search-v1/`