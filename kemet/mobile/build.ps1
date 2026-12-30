$ErrorActionPreference = "Stop"

$mobileDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectDir = Split-Path -Parent $mobileDir
$skillSrc = Join-Path $mobileDir "SKILL.md"
$kbSrc = Join-Path $projectDir "kb"
$deployDir = Join-Path $mobileDir "deployment"
$zipPath = Join-Path $deployDir "kemet-skill.zip"

if (-not (Test-Path -LiteralPath $skillSrc)) { throw "Missing $skillSrc" }
if (-not (Test-Path -LiteralPath $kbSrc)) { throw "Missing $kbSrc" }

$kbFiles = Get-ChildItem -LiteralPath $kbSrc -File -Filter "*.md" | Where-Object { $_.Name -ne "README.md" } | Sort-Object Name
if ($kbFiles.Count -eq 0) { throw "No knowledge base .md files found in $kbSrc" }

New-Item -ItemType Directory -Force -Path $deployDir | Out-Null

$stageDir = Join-Path $env:TEMP ("kemet-skill-stage-" + [Guid]::NewGuid().ToString("N"))
$stageKb = Join-Path $stageDir "kb"
New-Item -ItemType Directory -Force -Path $stageKb | Out-Null

try {
    Copy-Item -LiteralPath $skillSrc -Destination (Join-Path $stageDir "SKILL.md") -Force
    foreach ($f in $kbFiles) {
        Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $stageKb $f.Name) -Force
    }

    if (Test-Path -LiteralPath $zipPath) {
        Remove-Item -LiteralPath $zipPath -Force
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $stageFull = (Get-Item -LiteralPath $stageDir).FullName.TrimEnd('\')
    $zip = [System.IO.Compression.ZipFile]::Open($zipPath, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        $files = Get-ChildItem -LiteralPath $stageFull -Recurse -File | Sort-Object FullName
        foreach ($f in $files) {
            # Force forward slashes for cross-platform zip readers
            $rel = $f.FullName.Substring($stageFull.Length + 1).Replace('\', '/')
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f.FullName, $rel, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
        }
    } finally {
        $zip.Dispose()
    }

    $zipInfo = Get-Item -LiteralPath $zipPath
    Write-Host ("Built: {0} ({1} bytes)" -f $zipInfo.FullName, $zipInfo.Length)

    $check = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        Write-Host ("Entries ({0}):" -f $check.Entries.Count)
        foreach ($e in $check.Entries) {
            Write-Host ("  - {0} ({1} B)" -f $e.FullName, $e.Length)
        }
    } finally {
        $check.Dispose()
    }
} finally {
    if (Test-Path -LiteralPath $stageDir) {
        Remove-Item -LiteralPath $stageDir -Recurse -Force
    }
}
