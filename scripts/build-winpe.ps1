<#
.SYNOPSIS
    Builds the DocSkrillaKit Windows PE ISO with the Windows ADK.

.DESCRIPTION
    Wraps copype / dism / MakeWinPEMedia. The toolkit is staged into the mounted
    WinPE image, startnet.cmd launches the DocSkrillaKit launcher, and the result
    is an ISO in dist\ that make-usb.ps1 can write to a stick.

.PARAMETER Arch
    amd64 (default) or arm64. arm64 needs the matching ADK PE add-on.

.PARAMETER OutDir
    Where the ISO is written. Default: <repo>\dist

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build-winpe.ps1
#>
[CmdletBinding()]
param(
    [ValidateSet('amd64', 'arm64')]
    [string]$Arch = 'amd64',
    # Resolved in the body: $PSScriptRoot is empty while param() defaults bind
    # under Windows PowerShell 5.1, which made Join-Path throw before anything ran.
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path (Split-Path -Parent $PSCommandPath) '..')).Path
if (-not $OutDir) { $OutDir = Join-Path $repo 'dist' }
$OutDir = [System.IO.Path]::GetFullPath($OutDir)
$work = Join-Path $repo 'build\winpe'
$media = Join-Path $work 'media'
$mount = Join-Path $work 'mount'

function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this script from an elevated PowerShell session (WinPE capture and mounting need admin).'
    }
}

function Find-AdkTools {
    # copype.cmd ships with the WinPE add-on, under "Windows Preinstallation
    # Environment" - not under "Deployment Tools", where this used to look.
    $roots = @(
        "${env:ProgramFiles(x86)}\Windows Kits\10\Assessment and Deployment Kit",
        "$env:ProgramFiles\Windows Kits\10\Assessment and Deployment Kit"
    )
    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        $copype = Get-ChildItem -Path $root -Filter 'copype.cmd' -Recurse -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($copype) {
            return @{ Tools = $copype.DirectoryName; PeAddon = $copype.DirectoryName }
        }
    }
    throw 'Windows ADK deployment tools not found. Install the Windows ADK plus the "Windows PE add-on" and re-run.'
}

if (-not $IsWindows -and $PSVersionTable.PSVersion.Major -ge 6) {
    throw 'This script builds Windows media and must run on Windows.'
}

Write-Host 'DocSkrillaKit :: WinPE ISO build' -ForegroundColor Cyan
Assert-Admin
$adk = Find-AdkTools
Write-Host "  ADK tools : $($adk.Tools)"

# copype/MakeWinPEMedia read %WinPERoot% and %OSCDImgRoot%, which only the ADK's
# DandISetEnv.bat sets. A plain elevated PowerShell has neither, so copype would
# report "processor architecture was not found" for every architecture.
$adkDeploy = Join-Path (Split-Path $adk.PeAddon -Parent) 'Deployment Tools'
$env:WinPERoot = $adk.PeAddon
$env:OSCDImgRoot = Join-Path $adkDeploy "$Arch\Oscdimg"
$env:PATH = "$env:PATH;$env:OSCDImgRoot"
if (-not (Test-Path $env:OSCDImgRoot)) {
    throw "oscdimg not found at $env:OSCDImgRoot - is the ADK Deployment Tools feature installed?"
}

if (Test-Path $work) { Remove-Item $work -Recurse -Force }
New-Item -ItemType Directory -Path $work -Force | Out-Null
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null

# Run the ADK's own environment script first: copype needs DISMRoot as well as
# WinPERoot/OSCDImgRoot, and replicating its variable list by hand just breaks
# again on the next ADK release.
$adkEnv = Join-Path $adkDeploy 'DandISetEnv.bat'
if (-not (Test-Path $adkEnv)) { throw "ADK environment script not found: $adkEnv" }

Push-Location $adk.Tools
try {
    Write-Host '  copying WinPE base image...'
    & cmd.exe /c "call `"$adkEnv`" >nul && copype.cmd $Arch `"$media`"" | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "copype failed with exit code $LASTEXITCODE" }
}
finally {
    Pop-Location
}

# The ADK media ships boot\bootfix.bin, which drives the BIOS/El Torito side of
# "Press any key to boot from CD or DVD". Removing it settles the BIOS chain but
# does NOT settle UEFI: that prompt lives in efisys.bin, which is why the ISO
# below is built with efisys_noprompt.bin instead of MakeWinPEMedia.
$bootPrompt = Join-Path $media 'media\boot\bootfix.bin'
if (Test-Path $bootPrompt) {
    Remove-Item $bootPrompt -Force
    Write-Host '  bootfix.bin removed (BIOS-side prompt); UEFI is handled by efisys_noprompt'
}

$wim = Join-Path $media 'media\sources\boot.wim'
New-Item -ItemType Directory -Path $mount -Force | Out-Null
Write-Host '  mounting boot.wim...'
& dism.exe /Mount-Wim /WimFile:$wim /Index:1 /MountDir:$mount | Out-Host
if ($LASTEXITCODE -ne 0) { throw "dism /Mount-Wim failed with exit code $LASTEXITCODE" }

try {
    $stage = Join-Path $mount 'DocSkrillaKit'
    New-Item -ItemType Directory -Path $stage -Force | Out-Null

    foreach ($item in @('src', 'manifest', 'scripts', 'README.md', 'pyproject.toml')) {
        $source = Join-Path $repo $item
        if (Test-Path $source) {
            Copy-Item $source (Join-Path $stage $item) -Recurse -Force
        }
    }

    # Ship the bundled payloads, with zip archives already extracted: WinPE has
    # no unzip step at boot and the runner refuses to execute an archive, so an
    # un-staged media boots but can launch none of its tools.
    $payloadSource = Join-Path $repo 'payloads'
    if (Test-Path $payloadSource) {
        $hostPython = (Get-Command python -ErrorAction SilentlyContinue).Source
        if (-not $hostPython) { throw 'python not found on PATH - needed to stage payloads' }
        $stager = Join-Path $repo 'scripts\stage-payloads.py'
        & $hostPython $stager --dest (Join-Path $stage 'payloads') --manifest (Join-Path $repo 'manifest\tools.json') --target-arch $Arch | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "payload staging failed with exit code $LASTEXITCODE" }
    }
    else {
        Write-Warning 'payloads\ missing - the media will boot without any bundled tools.'
    }

    # Bundle an embeddable Python so the launcher runs inside WinPE (no store, no installer).
    $python = Join-Path $repo 'vendor\python-embed'
    if (Test-Path $python) {
        Copy-Item $python (Join-Path $stage 'python') -Recurse -Force
        Write-Host '  embedded Python: bundled'
    }
    else {
        Write-Warning 'vendor\python-embed missing - the media will boot but the Python launcher will not start.'
        Write-Warning 'Download the Windows embeddable zip (3.13 x64), extract it to vendor\python-embed, then graft'
        Write-Warning 'Lib\tkinter, DLLs\_tkinter.pyd, tcl86t.dll, tk86t.dll and the tcl\ directory from a full install.'
        Write-Warning 'The embeddable zip has no Tk, so the GUI cannot start without that graft.'
    }

    # WinPE already ships WinPE-PowerShell; add the scripting stack the toolkit needs.
    # Order matters: WinPE-PowerShell needs NetFx first, and DismCmdlets needs
    # PowerShell. The old order added PowerShell first and dism rejected both it
    # and DismCmdlets with 0x800F081E (not applicable).
    foreach ($package in @('WinPE-NetFx', 'WinPE-WMI', 'WinPE-Scripting', 'WinPE-PowerShell', 'WinPE-DismCmdlets')) {
        & dism.exe /Image:$mount /Add-Package /PackagePath:"$($adk.PeAddon)\$Arch\WinPE_OCs\$package.cab" /Quiet /NoRestart | Out-Null
        $packageExit = $LASTEXITCODE
        if ($packageExit -ne 0) { Write-Warning "optional package $package not added (exit $packageExit)" }
        else { Write-Host "  package $package added (exit 0)" }
    }

    $startnet = @'
@echo off
wpeinit
set PATH=%SYSTEMROOT%\system32;%SYSTEMROOT%;X:\DocSkrillaKit\python;X:\DocSkrillaKit\python\Scripts
rem PYTHONPATH is ignored: an embeddable runtime with a ._pth file reads its
rem search path only from that file, which points at ..\src.
if exist X:\DocSkrillaKit\python\python.exe (
    X:\DocSkrillaKit\python\python.exe -m docskrilla --manifest X:\DocSkrillaKit\manifest\tools.json info
    X:\DocSkrillaKit\python\python.exe -m docskrilla gui
    if errorlevel 1 (
        echo.
        echo The launcher could not start - usually Tk missing from the embedded Python.
        echo Falling back to the text console.
        X:\DocSkrillaKit\python\python.exe -m docskrilla info
    )
    rem Always end on a console. Without this, closing the launcher ends startnet and
    rem WinPE restarts, which leaves the machine on a dead screen instead of a prompt
    rem where a payload can be started by hand.
    echo.
    echo DocSkrillaKit: launcher closed. Type a tool path to run it, or 'exit' to restart.
    cmd.exe
) else (
    echo DocSkrillaKit: embedded Python missing from the media.
    cmd.exe
)
'@
    Set-Content -Path (Join-Path $mount 'Windows\System32\startnet.cmd') -Value $startnet -Encoding ASCII
    Write-Host '  startnet.cmd written'
}
finally {
    Write-Host '  unmounting boot.wim...'
    & dism.exe /Unmount-Wim /MountDir:$mount /Commit | Out-Host
    if ($LASTEXITCODE -ne 0) {
        & dism.exe /Unmount-Wim /MountDir:$mount /Discard | Out-Host
        throw 'Failed to commit the WinPE image; mount was discarded.'
    }
}

$iso = Join-Path $OutDir 'DocSkrillaKit.iso'
Write-Host '  building ISO...'
# MakeWinPEMedia builds with efisys.bin, whose UEFI boot entry stops at
# "Press any key to boot from CD or DVD" and falls through to PXE when nobody
# answers. efisys_noprompt.bin is the same loader without that prompt, so the
# ISO is built with oscdimg directly.
$oscdimg  = Join-Path $env:OSCDImgRoot 'oscdimg.exe'
$efiBoot  = Join-Path $env:OSCDImgRoot 'efisys_noprompt.bin'
$biosBoot = Join-Path $env:OSCDImgRoot 'etfsboot.com'
foreach ($tool in @($oscdimg, $efiBoot, $biosBoot)) {
    if (-not (Test-Path $tool)) { throw "ISO tool missing: $tool" }
}
Write-Host '  building ISO (efisys_noprompt, unattended boot)...'
& $oscdimg -m -o -u2 -udfver102 "-bootdata:2#p0,e,b$biosBoot#pEF,e,b$efiBoot" (Join-Path $media 'media') $iso | Out-Host
if ($LASTEXITCODE -ne 0) { throw "oscdimg failed with exit code $LASTEXITCODE" }

if (-not (Test-Path $iso)) { throw "ISO not produced at $iso" }
$size = [math]::Round((Get-Item $iso).Length / 1MB, 1)
$hash = (Get-FileHash $iso -Algorithm SHA256).Hash

Write-Host ''
Write-Host "Built  : $iso ($size MB)" -ForegroundColor Green
Write-Host "SHA256 : $hash"
Write-Host "Next   : scripts\make-usb.ps1 -Iso `"$iso`" -DiskNumber <n>"
Write-Host 'Test   : boot it in a VM in BOTH UEFI and legacy BIOS mode before trusting it on real hardware.'
