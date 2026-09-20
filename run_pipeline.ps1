# Automated Reproduction Pipeline - Fraud Review Platform
$ErrorActionPreference = "Stop"

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host " Starting End-to-End Pipeline Reproduction (Windows) " -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan

$PythonExe = ".\.venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment Python executable not found at $PythonExe."
    Exit 1
}

# Step 1: Split raw dataset into training, validation, and test partitions
Write-Host "`n[1/5] Running chronological data split..." -ForegroundColor Yellow
& $PythonExe analytics/split_data.py `
    --data-dir data/raw `
    --output data/processed/split_assignments.csv `
    --report evidence/data-split.json
if ($LASTEXITCODE -ne 0) { throw "Data split failed with exit code $LASTEXITCODE" }

# Step 2: Feature audit profiling
Write-Host "`n[2/5] Running training-only feature audit..." -ForegroundColor Yellow
& $PythonExe analytics/profile_features.py `
    --data-dir data/raw `
    --assignments data/processed/split_assignments.csv `
    --split-report evidence/data-split.json `
    --report evidence/feature-audit.json
if ($LASTEXITCODE -ne 0) { throw "Feature audit failed with exit code $LASTEXITCODE" }

# Step 3: Export native scoring bundle
Write-Host "`n[3/5] Exporting native categorical scoring bundle (Model V3)..." -ForegroundColor Yellow
& $PythonExe analytics/export_native_scoring.py `
    --data-dir data/raw `
    --assignments data/processed/split_assignments.csv `
    --split-report evidence/data-split.json `
    --audit evidence/feature-audit.json `
    --categorical-report evidence/categorical-search.json `
    --output src/models/scoring-model-v3 `
    --report evidence/native-scoring-export.json
if ($LASTEXITCODE -ne 0) { throw "Model export failed with exit code $LASTEXITCODE" }

# Step 4: Generate validation review queue
Write-Host "`n[4/5] Generating validation review queue (V3)..." -ForegroundColor Yellow
& $PythonExe analytics/build_native_validation_queue.py `
    --data-dir data/raw `
    --assignments data/processed/split_assignments.csv `
    --split-report evidence/data-split.json `
    --export-report evidence/native-scoring-export.json `
    --bundle src/models/scoring-model-v3 `
    --output data/processed/validation-review-v3 `
    --report evidence/validation-queue-v3.json
if ($LASTEXITCODE -ne 0) { throw "Queue generation failed with exit code $LASTEXITCODE" }

# Step 5: Build case-scoped investigation context store
Write-Host "`n[5/5] Building read-only investigation context store..." -ForegroundColor Yellow
& $PythonExe analytics/build_investigation_context.py `
    --data-dir data/raw `
    --assignments data/processed/split_assignments.csv `
    --split-report evidence/data-split.json `
    --queue-dir data/processed/validation-review-v3 `
    --queue-report evidence/validation-queue-v3.json `
    --output data/processed/investigation-context-v1 `
    --report evidence/investigation-context.json
if ($LASTEXITCODE -ne 0) { throw "Context store build failed with exit code $LASTEXITCODE" }

Write-Host "`n=====================================================" -ForegroundColor Green
Write-Host " Pipeline Completed Successfully. All Artifacts Ready " -ForegroundColor Green
Write-Host "=====================================================" -ForegroundColor Green