param(
    [string]$Dataset = 'D:\NCFU_Training\datasets\gemma-expanded-v3-extension',
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:PYTHONPATH = 'src'
$env:PYTHONIOENCODING = 'utf-8'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$root = 'D:\NCFU_Training'
$python = Join-Path $root '.venv-train\Scripts\python.exe'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$config = Get-Content -Raw (Join-Path $root 'gemma-qlora-expanded-v3.json') | ConvertFrom-Json -AsHashtable
$corpus = Get-Content -Raw (Join-Path $Dataset 'manifest.json') | ConvertFrom-Json
$config.dataset = (Resolve-Path -LiteralPath $Dataset).Path
$config.dataset_sha256 = $corpus.sha256
$config.dataset_policy = $corpus.dataset_policy
$config.initial_adapter = Join-Path $root 'runs\gemma-qlora-expanded-v3'
$config.output = Join-Path $root "runs\gemma-continuation-$stamp"
$config.epochs = 1
$config.learning_rate = 0.00002
$config.warmup_steps = [int][Math]::Ceiling(0.05 * [Math]::Ceiling($corpus.counts.train / 8))
$config.evaluate_holdout = $false
$config.semantic_eval = $false
$configured = Join-Path $root "gemma-continuation-$stamp.json"
$config | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8NoBOM $configured

$check = (& $python -m training.train_lora --config $configured --dry-run | Out-String) | ConvertFrom-Json
if ($LASTEXITCODE -or $check.status -ne 'READY') { throw "Preflight failed: $($check.status)" }
Write-Output "READY $configured"
if ($CheckOnly) { return }

$loaded = & lms ps | Out-String
if ($loaded -match 'GENERATING|PROCESSINGPROMPT') { throw 'Wait for the active LM Studio request.' }
$restore = $loaded -match 'gemma-4-12b-it-qat'
if ($restore) {
    & lms unload 'gemma-4-12b-it-qat'
    if ($LASTEXITCODE) { throw 'Could not unload the LM Studio model.' }
}
$trainingExit = 1
try {
    & $python -m training.train_lora --config $configured 2>&1 |
        Tee-Object -FilePath (Join-Path $root "gemma-continuation-$stamp.log")
    $trainingExit = $LASTEXITCODE
}
finally {
    if ($restore) {
        & lms load 'gemma-4-12b-it-qat' --gpu max --context-length 32768 --parallel 1 --yes
    }
}
if ($trainingExit) { exit $trainingExit }
Write-Output "OUTPUT $($config.output)"
