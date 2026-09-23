#!/bin/bash
set -e # Exit immediately if a command exits with a non-zero status

echo "--- Starting Fraud Review Platform Pipeline ---"

# 1. Split Data
echo "Splitting data..."
python analytics/split_data.py \
  --data-dir data/raw \
  --output data/processed/split_assignments.csv \
  --report evidence/data-split.json

# 2. Run Baselines
echo "Running Logistic Baseline..."
python analytics/train_logistic.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --report evidence/logistic-baseline.json

# 3. Profile Features
echo "Profiling features..."
python analytics/profile_features.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --report evidence/feature-audit.json

# 4. Train Categorical Search & Export Native Model
echo "Training Native Categorical Model..."
python analytics/train_categorical_search.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --audit evidence/feature-audit.json \
  --output data/processed/categorical-search-v1 \
  --report evidence/categorical-search.json

echo "Exporting Native Scoring Bundle..."
python analytics/export_native_scoring.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --audit evidence/feature-audit.json \
  --categorical-report evidence/categorical-search.json \
  --output src/models/scoring-model-v3 \
  --report evidence/native-scoring-export.json

# 5. Build Context & Validation Queue
echo "Building Validation Queue..."
python analytics/build_native_validation_queue.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --export-report evidence/native-scoring-export.json \
  --bundle src/models/scoring-model-v3 \
  --output data/processed/validation-review-v3 \
  --report evidence/validation-queue-v3.json

echo "Building Investigation Context..."
python analytics/build_investigation_context.py \
  --data-dir data/raw \
  --assignments data/processed/split_assignments.csv \
  --split-report evidence/data-split.json \
  --queue-dir data/processed/validation-review-v3 \
  --queue-report evidence/validation-queue-v3.json \
  --output data/processed/investigation-context-v1 \
  --report evidence/investigation-context.json

echo "--- Pipeline Complete ---"