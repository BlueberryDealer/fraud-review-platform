# Data and AI test: held-out evaluation of the fraud scoring model

**Result: PASS.** The deployed model was evaluated once on 88,581 held-out test
transactions after model selection was frozen. It reached an average precision of
**0.533** (95% interval 0.516–0.551), fifteen times the constant-prior baseline of
0.035. At the fixed review budget of 886 alerts, **777 alerts are labelled fraud**
(precision 87.7%, interval 85.8–90.5%), against 24 for the baseline. Performance is
lower than the validation result used for selection (average precision 0.604), by
more than sampling variation. Full results: `evidence/test-evaluation.json`.

| | |
| --- | --- |
| Date (UTC) | 2026-09-24, 14:15–14:18 |
| Run by | Mowli |
| Command | `python analytics/evaluate_test.py` |
| Model | XGBoost with native categorical features (`native_pooled`), bundle `src/models/scoring-model-v3`, version `028dc629…9f3b` |
| Environment | Python 3.13.12, numpy 2.5.3, pandas 3.0.5, xgboost 3.0.5, scikit-learn 1.8.0 |
| Automated tests | `tests/test_evaluate_test.py`, 9 tests |

## Objective

Measure how the selected model performs on transactions that played no part in
training or model selection, and state how much of the validation result carries
over to unseen data.

## Data

| Item | Detail |
| --- | --- |
| Source | IEEE-CIS Fraud Detection, Vesta Corporation, via Kaggle. Real, anonymised card-not-present transactions. Retrieval and fingerprints in `data/README.md` |
| Files | `train_transaction.csv` (683 MB, 590,540 rows), `train_identity.csv` (27 MB, 144,233 rows); SHA-256 recorded in the evidence |
| Label | `isFraud`: reported chargebacks, propagated by the provider to linked transactions |
| Features | 430 audited source fields: 12 transaction fields plus 418 audit candidates. `V107` excluded as constant. Definitions in `data/DATA_DICTIONARY.md` |
| Preprocessing | Fitted on training rows only; numeric fields signed-log transformed and imputed; categorical fields encoded natively by XGBoost with rare categories pooled |

| Partition | Transactions | Labelled fraud | Fraud rate | Identity coverage |
| --- | ---: | ---: | ---: | ---: |
| Training (earliest 70%) | 413,378 | 14,538 | 3.52% | 26.59% |
| Validation (next 15%) | 88,581 | 3,042 | 3.43% | 17.67% |
| Test (latest 15%) | 88,581 | 3,083 | 3.48% | 21.07% |

The split is chronological, so every evaluation looks forward in time, as the
service would. Boundaries were fixed before any label was examined
(`evidence/test-data-validation.md`, `evidence/data-split.json`).

## How the model was selected

Every configuration below was compared on the **validation** partition only. The test
partition was not read until selection was complete.

| Stage | Configuration | Validation AP | Record |
| --- | --- | ---: | --- |
| Floor | Constant prior | 0.0343 | `evidence/test-dummy-baseline.md` |
| Baseline | Logistic regression, 12 fields | 0.1920 | `evidence/test-logistic-baseline.md` |
| Algorithm | XGBoost, same 12 fields | 0.2184 | `evidence/test-xgboost-baseline.md` |
| Features | Audit of 419 candidate fields | — | `evidence/test-feature-audit.md` |
| Features | Logistic regression, 430 fields | 0.4896 | `evidence/test-expanded-comparison.md` |
| Features | XGBoost, 430 fields | 0.5175 | `evidence/test-expanded-comparison.md` |
| History | Plus strictly-earlier card1 history | 0.5170 | `evidence/test-history-features.md`, `evidence/test-history-ablation.md` |
| Tuning | Depth 4, 600 rounds | 0.5339 | `evidence/model-search.json` |
| Tuning | Depth 6, 300 rounds | 0.5504 | `evidence/model-search.json` |
| Tuning | Depth 6, 600 rounds (promoted) | 0.5671 | `evidence/model-search.json`, `evidence/test-scoring-export.md` |
| Tuning | 50/50 blend with logistic | 0.5521 | `evidence/model-search.json` |
| Encoding | Native categorical, unpooled | 0.6029 | `evidence/test-categorical-search.md` |
| Encoding | **Native categorical, pooled (selected)** | **0.6037** | `evidence/test-categorical-search.md`, `evidence/native-scoring-export.json` |

The two largest gains came from features, not algorithms: adding the audited fields
more than doubled average precision, and replacing one-hot encoding with native
categorical handling added another 0.037. The history features added nothing, most
likely because the provider's masked counting and time-delta fields already carry
similar card-level information.

## Method

1. Verify source files, split and model bundle against their recorded fingerprints.
2. Score validation with the exact deployed bundle and confirm it reproduces the
   recorded validation metrics. This proves the model tested is the model selected.
3. Score the 88,581 test transactions through the same standalone scorer the
   container uses. No training occurs.
4. Record that test labels are being read, then read them. The script refuses to run
   a second time unless a reason is given, and records that reason.
5. Compute the same metrics used throughout selection, a constant-prior baseline, and
   95% percentile bootstrap intervals from 1,000 resamples (seed 2006).

The alert policy is the one fixed before modelling began: the top 1% of transactions
by score, 886 alerts for this partition.

## Expected result

Set before running: the evaluation completes once; the model exceeds the constant-prior
baseline on average precision and at the alert budget, with intervals that exclude the
baseline; and test performance is at or below validation, because validation was used
to choose among thirteen configurations.

## Actual result

| Metric | Validation | Test | Test 95% interval | Change |
| --- | ---: | ---: | --- | ---: |
| Average precision | 0.6037 | **0.5334** | 0.5161 – 0.5506 | −11.6% |
| ROC-AUC | 0.9231 | **0.9047** | 0.8986 – 0.9105 | −2.0% |
| Precision at 886 alerts | 92.8% | **87.7%** | 85.8% – 90.5% | −5.5% |
| Recall at 886 alerts | 27.0% | **25.2%** | 24.4% – 26.3% | −6.7% |
| Labelled fraud in 886 alerts | 822 | **777** | | −45 |
| Constant-prior baseline AP | 0.0343 | 0.0348 | | |
| Constant-prior fraud in 886 alerts | | 24 | | |

![Held-out test confusion matrices](confusion-matrix-test.png)

At the review budget, 777 of 886 alerts are labelled fraud and 109 are false alarms;
2,306 fraud cases fall outside the 1% reviewed. A 0.5 threshold catches more fraud
(1,106) but raises 59% more alerts at lower precision. Drawn by
`analytics/plot_confusion_matrix.py` from `test_metrics` in `test-evaluation.json`.

All three expectations were met. The evaluation ran once (`"repeat": null`), and the
bundle reproduced its validation metrics exactly before the test set was read.

## Interpretation

**The model carries substantial value onto unseen data.** On test it ranks fraud
fifteen times better than chance by average precision, and an analyst working the
886-alert queue meets 777 labelled frauds instead of 24.

**The gap from validation is real.** For all four headline metrics the validation
value lies outside the test interval, so the drop is not sampling noise. Three causes
are plausible and this data cannot separate them: selection optimism from choosing the
best of thirteen configurations on validation; the test period lying furthest from the
training period; and test labels having had the least time to mature under the 120-day
chargeback rule. Two other explanations are ruled out. The fraud rate barely moved
(3.43% to 3.48%), and identity coverage moved *towards* the training level (17.7% to
21.1%, against 26.6% in training), so neither prevalence nor identity drift accounts
for the drop.

**The review queue held up better than the ranking as a whole.** Precision in the top
1% fell by 5.5% in relative terms, half the 11.6% relative fall in average precision.
Most of the deterioration lies below the review budget, among transactions an analyst
would not see.

**Scores drifted upwards, and the budget policy absorbed it.** Mean score rose from
0.0293 to 0.0318 and the 99th percentile from 0.774 to 0.813. At a fixed 0.5
threshold that shift would have raised 7.1% more alerts (1,315 to 1,409) at lower
precision (86.0% to 78.5%). Ranking to a fixed 1% budget keeps analyst workload at 886
alerts by construction. This is measured support for choosing a budget over a
threshold, and the score distribution recorded here is the baseline against which a
live deployment would monitor drift.

## Limitations

- Evaluated once, on one later period. The intervals describe sampling variation within
  that period, not how performance would change further into the future.
- The model is trained on the training partition only and was not refitted on training
  plus validation before testing.
- Scores are uncalibrated; the Brier score worsened from 0.0199 to 0.0222 on test. They
  are used for ranking, not as probabilities of fraud.
- Labels are reported chargebacks, some propagated across linked accounts by the data
  provider, and are not independently verified outcomes.
- The masked engineered fields (`C`, `D`, `V` groups) are computed by the provider under
  rules that are not published, so their availability at a real scoring moment is not
  established.

## Responsible use

The score ranks transactions for human review; it never approves or declines a payment,
and the analyst workspace keeps an append-only history of every review decision.
Because roughly one alert in eight is not labelled fraud on test, the review step is
essential rather than a formality. The dataset is anonymised and contains no personal data. `card1` is a shared
code, not an identity, and the service describes it that way.

## Reproduction

```bash
python analytics/evaluate_test.py
```

This requires the raw Kaggle files in `data/raw/`. It will refuse to run again because
the test labels have been read; that refusal is intended. A deliberate repeat needs
`--repeat-reason`, which is recorded in the report.

## Artefacts

- `evidence/test-evaluation.json`: full metrics, intervals, provenance and hashes
- `analytics/evaluate_test.py`: the evaluation script
- `tests/test_evaluate_test.py`: tests for single-use enforcement, reproduction checks and the bootstrap
- `src/models/scoring-model-v3/`: the evaluated bundle, identical to the one in the container image