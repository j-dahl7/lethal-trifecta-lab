#Requires -Version 7.0
<#
.SYNOPSIS
    Removes only an exactly named and fully ownership-tagged lab resource group.

.DESCRIPTION
    Fails closed if the resource group identity or any top-level resource lacks
    the required lab ownership tags. Use -WhatIf before deletion.
#>

[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param(
    [Parameter()]
    [ValidatePattern('^[a-z0-9](?:[a-z0-9-]{1,18}[a-z0-9])$')]
    [string]$ProjectName = 'trifecta-lab',

    [Parameter()]
    [ValidatePattern('^[0-9a-fA-F-]{36}$')]
    [string]$SubscriptionId,

    [Parameter(Mandatory)]
    [ValidatePattern('^[a-f0-9]{32}\z')]
    [string]$CreationId,

    [switch]$NoWait
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
. (Join-Path $PSScriptRoot 'LabIdentity.ps1')
$resourceGroupName = "$ProjectName-rg"
$account = az account show --output json --only-show-errors | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $account.id) { throw 'Subscription discovery failed.' }
if (-not $SubscriptionId) {
    $SubscriptionId = $account.id
}
if ($account.id -ne $SubscriptionId) {
    throw "Active subscription '$($account.id)' does not match requested subscription '$SubscriptionId'."
}

$exists = az group exists `
    --name $resourceGroupName `
    --subscription $SubscriptionId `
    --output tsv `
    --only-show-errors
if ($LASTEXITCODE -ne 0 -or $exists -notin 'true','false') { throw 'Group lookup failed.' }
if ($exists -eq 'false') {
    Write-Host "Resource group '$resourceGroupName' does not exist; nothing to remove." -ForegroundColor Yellow
    return
}

$null = Get-LabInventory $ProjectName $SubscriptionId $CreationId

$target = "/subscriptions/$SubscriptionId/resourceGroups/$resourceGroupName"
if ($PSCmdlet.ShouldProcess($target, 'Delete fully ownership-validated lab resource group')) {
    $arguments = @(
        'group', 'delete',
        '--name', $resourceGroupName,
        '--subscription', $SubscriptionId,
        '--yes',
        '--only-show-errors'
    )
    if ($NoWait) { $arguments += '--no-wait' }
    $null = Get-LabInventory $ProjectName $SubscriptionId $CreationId
    az @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Group deletion failed.' }
    if (-not $NoWait) {
        $remaining = az group exists --name $resourceGroupName --subscription $SubscriptionId --output tsv --only-show-errors
        if ($LASTEXITCODE -ne 0 -or $remaining -isnot [string] -or $remaining -cne 'false') {
            throw 'Deletion was acknowledged but absence could not be verified. Reconcile before retrying.'
        }
    }
    Write-Host "Owned lab resource-group deletion $(if ($NoWait) { 'submitted' } else { 'completed' })." -ForegroundColor Green
} elseif ($WhatIfPreference) {
    Write-Host 'Cleanup preview complete; no resources were deleted.' -ForegroundColor Green
}
