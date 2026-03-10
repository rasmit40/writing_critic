param(
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
$priorNativeErrPref = $null

if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $priorNativeErrPref = $PSNativeCommandUseErrorActionPreference
    $PSNativeCommandUseErrorActionPreference = $false
}

try {
    Set-Location -Path $PSScriptRoot

    Write-Host "Using Python: $PythonExe"
    & $PythonExe --version

    try {
        $isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).
            IsInRole([Security.Principal.WindowsBuiltinRole]::Administrator)
        if ($isAdmin) {
            Write-Warning "This shell is running as Administrator. PyInstaller may warn, but builds can still succeed."
        }
    } catch {
        Write-Warning "Could not determine Administrator status."
    }

    Write-Host "Checking PyInstaller..."
    & $PythonExe -c "import PyInstaller; print(PyInstaller.__version__)"
    if ($LASTEXITCODE -ne 0) {
        Write-Error "PyInstaller is not installed. Install with: pip install pyinstaller"
    }

    $distPath = Join-Path $PSScriptRoot "dist\writing_critic"
    $workPath = Join-Path $PSScriptRoot "build\pyinstaller"
    $specPath = $workPath
    $critiqueSchemaPath = Join-Path $PSScriptRoot "critique_schema.json"
    $summarySchemaPath = Join-Path $PSScriptRoot "chapter_summary_schema.json"

    if (!(Test-Path $critiqueSchemaPath)) {
        Write-Error "Missing file: $critiqueSchemaPath"
    }
    if (!(Test-Path $summarySchemaPath)) {
        Write-Error "Missing file: $summarySchemaPath"
    }

    Write-Host "Building critique_chapter.exe..."
    & $PythonExe -m PyInstaller `
        --noconfirm `
        --clean `
        --name critique_chapter `
        --distpath $distPath `
        --workpath $workPath `
        --specpath $specPath `
        --add-data "${critiqueSchemaPath};." `
        --add-data "${summarySchemaPath};." `
        critique_chapter.py
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to build critique_chapter.exe"
    }

    Write-Host "Building critique_gui.exe..."
    & $PythonExe -m PyInstaller `
        --noconfirm `
        --clean `
        --windowed `
        --name critique_gui `
        --distpath $distPath `
        --workpath $workPath `
        --specpath $specPath `
        critique_gui.py
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to build critique_gui.exe"
    }

    Write-Host ""
    Write-Host "Build complete."
    Write-Host "Output folder: $distPath"
    Write-Host "Run GUI: $distPath\critique_gui.exe"
}
finally {
    if ($null -ne $priorNativeErrPref) {
        $PSNativeCommandUseErrorActionPreference = $priorNativeErrPref
    }
}
