import os
import shutil
import subprocess
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 is not available")
class PowerShellSafetyTests(unittest.TestCase):
    def test_readiness_retries_without_exposing_provider_content(self):
        harness = textwrap.dedent(
            r"""
            $ErrorActionPreference = 'Stop'
            $errors = $null
            $ast = [System.Management.Automation.Language.Parser]::ParseFile($env:LAB_TEST_SCRIPT, [ref]$null, [ref]$errors)
            if ($errors) { throw 'Invalid readiness script.' }
            $fn = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Wait-LabHealth'}, $true)
            . ([scriptblock]::Create($fn.Extent.Text))
            function Start-Sleep { param($Seconds) }
            function Invoke-WebRequest {
                $state.calls++
                if ($state.calls -eq 1) { throw 'PRIVATE-ERROR' }
                $body = if ($state.calls -eq 2) { '' }
                        elseif ($state.fail -or $state.calls -eq 3) { '<html>PRIVATE-BODY</html>' }
                        else { '{"status":"healthy","service":"trifecta-gate"}' }
                @{StatusCode=200;Content=$body}
            }
            $state = @{calls=0;fail=$false}
            Wait-LabHealth 'https://fixture.invalid'
            if ($state.calls -ne 4) { throw 'Unexpected recovery count.' }
            $state = @{calls=0;fail=$true}
            $failure = ''
            try { Wait-LabHealth 'https://fixture.invalid' } catch { $failure = $_.Exception.Message }
            if ($state.calls -ne 18 -or $failure -notmatch 'bounded' -or $failure -match 'PRIVATE') {
                throw 'Readiness retry or disclosure contract failed.'
            }
            'OK'
            """
        )
        result = subprocess.run(
            ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", harness],
            capture_output=True, text=True, check=False, timeout=20,
            env=dict(os.environ, LAB_TEST_SCRIPT=str(ROOT / "scripts" / "Test-Lab.ps1")),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)

    def test_cleanup_preview_collision_and_owned_delete_contract(self):
        harness = textwrap.dedent(
            r"""
            $ErrorActionPreference = 'Stop'
            $global:scenario = 'owned'
            $global:deletes = @()
            $global:deployments = 0
            $global:reads = 0
            $global:creation = 'b' * 32
            $global:sub = '11111111-1111-1111-1111-111111111111'
            $global:base = "/subscriptions/$global:sub/resourceGroups/trifecta-lab-rg"
            $global:tags = @{'nlzt-owner'='lethal-trifecta-lab';project='trifecta-lab';environment='lab';purpose='lethal-trifecta-demo'}
            $global:tags['nlzt-creation'] = $global:creation
            function global:az {
                $global:LASTEXITCODE = 0
                $request = $args -join ' '
                if ($request -match '^version') { '{"version":"mock"}'; return }
                if ($request -match '^ad signed-in-user') { $global:sub; return }
                if ($request -match '^account show') {
                    @{id=$global:sub;name='Lab'} | ConvertTo-Json; return
                }
                if ($request -match '^group exists') {
                    if ($global:deletes.Count) { 'false' } else { 'true' }
                    return
                }
                if ($request -match '^group show') {
                    @{id=$global:base;name='trifecta-lab-rg';tags=$global:tags;location='eastus'} | ConvertTo-Json
                    return
                }
                if ($request -match '^resource list') {
                    $global:reads++
                    $pairs = @{
                        'Microsoft.DocumentDB/databaseAccounts'='trifecta-lab-cosmos-abc123'
                        'Microsoft.KeyVault/vaults'='trifecta-lab-kv-abc123'
                        'Microsoft.Storage/storageAccounts'='trifectalabfnabc123'
                        'Microsoft.Web/serverfarms'='trifecta-lab-plan'
                        'Microsoft.Web/sites'='trifecta-lab-gate-abc123'
                        'Microsoft.Insights/components'='trifecta-lab-insights'
                        'Microsoft.OperationalInsights/workspaces'='trifecta-lab-logs'
                        'Microsoft.Insights/dataCollectionEndpoints'='trifecta-lab-dce'
                        'Microsoft.Insights/dataCollectionRules'='trifecta-lab-dcr'
                    }
                    $items = @(foreach ($type in $pairs.Keys) {
                        @{id="$global:base/providers/$type/$($pairs[$type])";type=$type;name=$pairs[$type];tags=$global:tags.Clone()}
                    })
                    switch ($global:scenario) {
                        foreign { $items[0].id += '-foreign' }
                        partial { $items[0].tags.Remove('purpose') }
                        duplicate { $items[0] = $items[1] }
                        missing { $items = $items[1..8] }
                        mixed { $items[0].tags['nlzt-creation'] = 'c' * 32 }
                        unmarked { $items[0].tags.Remove('nlzt-creation') }
                        drift { if ($global:reads -gt 1) { $items[0].tags['nlzt-creation'] = 'c' * 32 } }
                    }
                    ConvertTo-Json -InputObject $items -Depth 5
                    return
                }
                if ($request -match '^deployment sub create') {
                    $global:deployments++
                    $global:LASTEXITCODE = 1
                    return
                }
                if ($request -match '^group delete') { $global:deletes += $request; return }
                throw "Unexpected mock call $request"
            }

            $preview = & $env:REMOVE_LAB_SCRIPT -ProjectName 'trifecta-lab' -CreationId $global:creation -WhatIf 6>&1 | Out-String
            if ($preview -notmatch 'Cleanup preview complete; no resources were deleted') {
                throw "Cleanup preview summary missing: $preview"
            }
            if ($global:deletes.Count -ne 0) { throw 'WhatIf issued a group delete' }

            foreach ($case in 'foreign','partial','duplicate','missing','mixed','unmarked','drift') {
                $global:scenario = $case
                $global:reads = 0
                $blocked = $false
                try { & $env:REMOVE_LAB_SCRIPT -CreationId $global:creation -Confirm:$false } catch { $blocked = $true }
                if (-not $blocked -or $global:deletes.Count) { throw "Unsafe cleanup for $case" }
                try { & $env:DEPLOY_LAB_SCRIPT -UpdateExisting } catch {}
                if ($global:deployments) { throw "Updated invalid inventory $case" }
            }
            $global:scenario = 'owned'
            try { & $env:DEPLOY_LAB_SCRIPT -CleanupOnFailure } catch {}
            try { & $env:DEPLOY_LAB_SCRIPT -UpdateExisting -CleanupOnFailure } catch {}
            if ($global:deployments -or $global:deletes.Count) { throw 'Collision caused writes' }
            $failed = $false
            try { & $env:DEPLOY_LAB_SCRIPT -UpdateExisting } catch { $failed = $true }
            if (-not $failed -or $global:deployments -ne 1 -or $global:deletes.Count) { throw 'Unsafe failed update' }
            try { & $env:REMOVE_LAB_SCRIPT -Confirm:$false -CreationId ('a' * 32) } catch {}
            if ($global:deletes.Count) { throw 'Different run caused deletion' }
            $null = & $env:REMOVE_LAB_SCRIPT -ProjectName 'trifecta-lab' -CreationId $global:creation -Confirm:$false 6>&1
            if ($global:deletes.Count -ne 1) {
                throw "Expected one owned group delete, got $($global:deletes.Count)"
            }
            if ($global:deletes[0] -notmatch '--name trifecta-lab-rg') {
                throw "Delete targeted the wrong group: $($global:deletes[0])"
            }
            'OK'
            """
        )
        environment = os.environ.copy()
        environment["REMOVE_LAB_SCRIPT"] = str(ROOT / "scripts" / "Remove-Lab.ps1")
        environment["DEPLOY_LAB_SCRIPT"] = str(ROOT / "scripts" / "Deploy-Lab.ps1")
        result = subprocess.run(
            ["pwsh", "-NoLogo", "-NoProfile", "-Command", harness],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
