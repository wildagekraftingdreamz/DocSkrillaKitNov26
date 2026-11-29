<#
.SYNOPSIS
    Writes a DocSkrillaKit ISO to a USB stick, refusing to touch the system disk.

.DESCRIPTION
    Formats the target stick as FAT32/NTFS, mounts the ISO read-only and copies
    its contents. This is what Rufus does in "ISO mode" and it keeps the USB
    bootable in both UEFI and legacy mode.

    DESTRUCTIVE: the selected disk is erased. The script refuses system/boot
    disks and asks for typed confirmation unless -Yes is supplied.

.PARAMETER Iso
    Path to the built ISO.

.PARAMETER DiskNumber
    Physical disk number from Get-Disk. Verify with: Get-Disk | Format-Table

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\make-usb.ps1 -Iso dist\DocSkrillaKit.iso -DiskNumber 3
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Iso,
    [Parameter(Mandatory = $true)][int]$DiskNumber,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path $Iso)) { throw "ISO not found: $Iso" }
$Iso = (Resolve-Path $Iso).Path

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run elevated: partitioning a disk requires administrator rights.'
}

$disk = Get-Disk -Number $DiskNumber -ErrorAction SilentlyContinue
if (-not $disk) { throw "No physical disk with number $DiskNumber. Run 'Get-Disk' to list disks." }
if ($disk.IsSystem -or $disk.IsBoot) {
    throw "Refusing: disk $DiskNumber is the system or boot disk."
}
$isoSize = (Get-Item $Iso).Length
if ($disk.Size -lt $isoSize) {
    throw ("Disk {0} is {1:N1} GB but the ISO needs {2:N1} GB." -f $DiskNumber, ($disk.Size / 1GB), ($isoSize / 1GB))
}

Write-Host 'Target disk' -ForegroundColor Yellow
Write-Host ("  #{0}  {1}  {2:N1} GB  bus={3}  model={4}" -f `
    $disk.Number, $disk.FriendlyName, ($disk.Size / 1GB), $disk.BusType, $disk.Model)
Write-Warning 'Everything on this disk will be erased.'

if (-not $Yes) {
    $answer = Read-Host "Type ERASE to continue"
    if ($answer -ne 'ERASE') { Write-Host 'Aborted.'; return }
}

Write-Host 'Clearing disk and creating one active partition...'
Clear-Disk -Number $DiskNumber -RemoveData -RemoveOEM -Confirm:$false
Initialize-Disk -Number $DiskNumber -PartitionStyle MBR
$partition = New-Partition -DiskNumber $DiskNumber -UseMaximumSize -IsActive -AssignDriveLetter
Format-Volume -Partition $partition -FileSystem NTFS -NewFileSystemLabel 'DOCSKRILLA' -Confirm:$false | Out-Null
$target = "$($partition.DriveLetter):\"
Write-Host "  target volume: $target"

$image = Mount-DiskImage -ImagePath $Iso -PassThru
try {
    $volume = $image | Get-Volume
    if (-not $volume -or -not $volume.DriveLetter) {
        throw 'The ISO mounted without a drive letter. Mount it manually, or use a raw image tool instead.'
    }
    $source = "$($volume.DriveLetter):\"
    Write-Host "  copying from $source ..."
    $robocopyArgs = @($source, $target, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/R:1', '/W:1')
    & robocopy.exe @robocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }
    Write-Host '  copy complete'
}
finally {
    Dismount-DiskImage -ImagePath $Iso | Out-Null
}

Write-Host ''
Write-Host "USB ready: $target" -ForegroundColor Green
Write-Host 'Next: boot the target machine, pick the USB device (F12/F8/Esc), test UEFI and legacy.'
