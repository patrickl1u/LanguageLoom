param(
    [switch]$Apply,
    [switch]$ReviewedOnly,
    [switch]$AllDecks,
    [switch]$Foreground,
    [switch]$AllowFallback,
    [int]$BatchSize = 10,
    [int]$SleepSeconds = 300,
    [int]$MaxBatches = 0,
    [string]$EnvFile = ".env.prod"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$LogDir = Join-Path $ProjectRoot "data\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogPath = Join-Path $LogDir "sentence_audio_backfill_$Timestamp.log"
$ErrorLogPath = Join-Path $LogDir "sentence_audio_backfill_$Timestamp.err.log"

$Args = @(
    "run",
    "--directory", $ProjectRoot,
    "python",
    "-X", "utf8",
    "-m", "scripts.backfill_anki_sentence_audio",
    "--env-file", (Join-Path $ProjectRoot $EnvFile),
    "--batch-size", "$BatchSize",
    "--sleep-seconds", "$SleepSeconds",
    "--max-batches", "$MaxBatches"
)

if ($Apply) {
    $Args += "--apply"
}

if ($ReviewedOnly) {
    $Args += "--reviewed-only"
}

if ($AllDecks) {
    $Args += "--all-decks"
}

if ($AllowFallback) {
    $Args += "--allow-fallback"
}

if ($Foreground) {
    Write-Host "Running sentence-audio backfill in this terminal."
    & uv @Args
    exit $LASTEXITCODE
}

$Process = Start-Process `
    -FilePath "uv" `
    -ArgumentList $Args `
    -WorkingDirectory $ProjectRoot `
    -RedirectStandardOutput $LogPath `
    -RedirectStandardError $ErrorLogPath `
    -WindowStyle Hidden `
    -PassThru

Write-Host "Started sentence-audio backfill."
Write-Host "PID: $($Process.Id)"
Write-Host "Log: $LogPath"
Write-Host "Error log: $ErrorLogPath"
