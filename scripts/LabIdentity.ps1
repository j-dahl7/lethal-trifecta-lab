# Shared deployment, update, client and removal checks.
function Assert-LabTags {
    param($Resource, [string]$ProjectName, [string]$CreationId)
    $tags = $Resource.tags
    if ($tags.'nlzt-owner' -cne 'lethal-trifecta-lab' -or $tags.project -cne $ProjectName -or
        $tags.environment -cne 'lab' -or $tags.purpose -cne 'lethal-trifecta-demo' -or
        $CreationId -cnotmatch '^[a-f0-9]{32}\z' -or $tags.'nlzt-creation' -cne $CreationId) {
        throw 'Missing or mismatched lab ownership tags.'
    }
}

function Get-LabInventory {
    param([string]$ProjectName, [string]$SubscriptionId, [string]$CreationId)
    $name = "$ProjectName-rg"
    $base = "/subscriptions/$SubscriptionId/resourceGroups/$name"
    $group = az group show --name $name --subscription $SubscriptionId -o json --only-show-errors | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $group.id -ne $base -or $group.name -cne $name) {
        throw 'Unexpected resource group identity.'
    }
    # Read-only callers can check group consistency. Cleanup always supplies
    # an independently retained deployment ID for both inventory reads.
    if (-not $CreationId) { $CreationId = [string]$group.tags.'nlzt-creation' }
    Assert-LabTags $group $ProjectName $CreationId
    $resources = az resource list --resource-group $name --subscription $SubscriptionId -o json --only-show-errors | ConvertFrom-Json -NoEnumerate
    if ($LASTEXITCODE -ne 0 -or $resources -isnot [array] -or $resources.Count -ne 9) {
        throw 'Incomplete or unexpected ARM resource inventory. Inspect the group manually.'
    }
    $cosmos = @($resources | Where-Object type -eq 'Microsoft.DocumentDB/databaseAccounts')
    if ($cosmos.Count -ne 1 -or $cosmos[0].name -cnotmatch "^$ProjectName-cosmos-([a-z0-9]{6})\z") {
        throw 'Invalid Cosmos resource name or count.'
    }
    $suffix = $Matches[1]
    $expected = @{
        'Microsoft.DocumentDB/databaseAccounts' = "$ProjectName-cosmos-$suffix"
        'Microsoft.KeyVault/vaults' = "$ProjectName-kv-$suffix"
        'Microsoft.Storage/storageAccounts' = "$($ProjectName.Replace('-', ''))fn$suffix"
        'Microsoft.Web/serverfarms' = "$ProjectName-plan"
        'Microsoft.Web/sites' = "$ProjectName-gate-$suffix"
        'Microsoft.Insights/components' = "$ProjectName-insights"
        'Microsoft.OperationalInsights/workspaces' = "$ProjectName-logs"
        'Microsoft.Insights/dataCollectionEndpoints' = "$ProjectName-dce"
        'Microsoft.Insights/dataCollectionRules' = "$ProjectName-dcr"
    }
    $appName = $expected['Microsoft.Web/sites']
    foreach ($resource in $resources) {
        $type = [string]$resource.type
        if (-not $expected.ContainsKey($type) -or $expected[$type] -cne $resource.name -or
            $resource.id -ne "$base/providers/$type/$($expected[$type])") {
            throw 'Unexpected, duplicate or foreign resource identifier.'
        }
        Assert-LabTags $resource $ProjectName $CreationId
        $expected.Remove($type)
    }
    if ($expected.Count) { throw 'Incomplete resource inventory.' }
    return [pscustomobject]@{ AppName = $appName; GroupId = $base; Location = $group.location }
}

function Assert-LabOrigin {
    param([string]$ProjectName, [string]$SubscriptionId, [string]$Url)
    $lab = Get-LabInventory $ProjectName $SubscriptionId
    $id = "$($lab.GroupId)/providers/Microsoft.Web/sites/$($lab.AppName)"
    $app = az functionapp show --ids $id --subscription $SubscriptionId -o json --only-show-errors | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $app.id -ne $id -or $app.name -cne $lab.AppName -or
        $app.defaultHostName -cnotmatch '^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.azurewebsites\.net\z' -or
        $Url -cne "https://$($app.defaultHostName)") {
        throw 'The supplied URL does not match the verified Function App origin.'
    }
}
