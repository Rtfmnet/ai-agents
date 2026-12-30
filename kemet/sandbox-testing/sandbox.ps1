<#
.SYNOPSIS
  Convenience entrypoint for Kemet mobile skill A/B sandbox testing.
.EXAMPLE
  .\sandbox-testing\sandbox.ps1 prepare
  .\sandbox-testing\sandbox.ps1 diff
  .\sandbox-testing\sandbox.ps1 freeze
  .\sandbox-testing\sandbox.ps1 dry-run
  .\sandbox-testing\sandbox.ps1 run --mode tools --judge
  .\sandbox-testing\sandbox.ps1 ask "Скільки ветеранів треба за карту ДБ вночі?"
  .\sandbox-testing\sandbox.ps1 interactive
  .\sandbox-testing\sandbox.ps1 build-kemet2
#>

param(
    [Parameter(Position = 0)]
    [ValidateSet("prepare", "diff", "freeze", "unfreeze", "build-kemet2", "dry-run", "run", "ask", "interactive", "init-manual", "eval", "help")]
    [string]$Action = "help",

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RestArgs
)

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$preparePy = Join-Path $dir "prepare_sandboxes.py"
$runPy = Join-Path $dir "run_ab.py"
$evalPy = Join-Path $dir "evaluate_run.py"

if (-not $RestArgs) { $RestArgs = @() }

switch ($Action) {
    "prepare" {
        & python $preparePy @RestArgs
    }
    "diff" {
        & python $preparePy --show-diff @RestArgs
    }
    "freeze" {
        & python $preparePy --freeze-baseline @RestArgs
    }
    "unfreeze" {
        & python $preparePy --unfreeze-baseline @RestArgs
    }
    "build-kemet2" {
        & python $preparePy --build-kemet2 @RestArgs
    }
    "dry-run" {
        & python $runPy --dry-run @RestArgs
    }
    "run" {
        & python $runPy @RestArgs
    }
    "ask" {
        if ($RestArgs.Count -eq 0) {
            Write-Error "Usage: .\sandbox-testing\sandbox.ps1 ask `"<your prompt>`" [extra flags...]"
            exit 2
        }
        $promptText = $RestArgs[0]
        $extra = if ($RestArgs.Count -gt 1) { $RestArgs[1..($RestArgs.Count - 1)] } else { @() }
        & python $runPy --prompt $promptText @extra
    }
    "interactive" {
        & python $runPy --interactive @RestArgs
    }
    "init-manual" {
        $name = if ($RestArgs.Count -gt 0) { $RestArgs[0] } else { "manual" }
        & python $evalPy --init-template $name
    }
    "eval" {
        & python $evalPy @RestArgs
    }
    default {
        Write-Host "Kemet Mobile A/B Test Sandbox Commands:"
        Write-Host "  prepare                  - Refresh isolated sandboxes (deployed vs local) & check limits"
        Write-Host "  diff                     - Refresh sandboxes and print unified diff (deployed -> local)"
        Write-Host "  freeze                   - Pin current mobile/deployment/kemet-skill.zip as baseline"
        Write-Host "  unfreeze                 - Remove pinned baseline (compare against mobile/deployment zip)"
        Write-Host "  build-kemet2             - Build artifacts/kemet2-skill.zip for real phone A/B testing"
        Write-Host "  dry-run [args]           - Run full suite pipeline offline (no API calls)"
        Write-Host "  run [args]               - Run prompt suite against Gemini API (e.g. --tag errata --mode tools --judge)"
        Write-Host "  ask `"<prompt>`" [args]    - Run one ad-hoc prompt on A (deployed) vs B (local)"
        Write-Host "  interactive [args]       - Interactive side-by-side A/B chat in terminal"
        Write-Host "  init-manual [name]       - Create blank results.json for phone/subagent A/B run"
        Write-Host "  eval <results.json>      - Re-run auto-checks and rebuild report.md"
    }
}

exit $LASTEXITCODE
