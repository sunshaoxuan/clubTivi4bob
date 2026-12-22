param([int]$FixturePid, [string]$FixtureDirectory)
$ErrorActionPreference='Stop'
$source=Join-Path $PSScriptRoot '..\..\assets\updater'
foreach($file in 'installer_worker.ps1','progress_ui.ps1','worker.ps1'){
  $tokens=$null;$errors=$null
  $ast=[Management.Automation.Language.Parser]::ParseInput(
    [IO.File]::ReadAllText((Join-Path $source $file)),[ref]$tokens,[ref]$errors)
  if($errors.Count){throw ($errors|Out-String)}
  if($file -eq 'installer_worker.ps1'){
    $resultFunction=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Wait-ForSetupResult'},$true)
    . ([scriptblock]::Create($resultFunction.Extent.Text))
  }
}
$definition=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Wait-ForUpdateExit'},$true)
. ([scriptblock]::Create($definition.Extent.Text))
function Write-Log([string]$message){Write-Output $message}
if($FixturePid){
  $CurrentPid=$FixturePid
  $player=Get-Process -Id $CurrentPid
  $prefix=Join-Path $env:TEMP 'BobTVUpdaterTests\exit-'
  if(!$FixtureDirectory.StartsWith($prefix) -or $player.Path -ne (Join-Path $FixtureDirectory 'BobTV.exe')){
    throw 'Unexpected fixture process'
  }
  $setup=[pscustomobject]@{HasExited=$true}
  try {
    Wait-ForUpdateExit $player $FixtureDirectory $setup 1
    throw 'Expected early Setup failure'
  } catch {if($_.Exception.Message -ne 'Setup exited before BobTV closed'){throw}}
  $setup.HasExited=$false
  try {
    Wait-ForUpdateExit $player (Join-Path $FixtureDirectory 'other') $setup 1
    throw 'Expected mismatched directory refusal'
  } catch {if($_.Exception.Message -ne 'Refusing to stop an unrelated process'){throw}}
  if($player.HasExited){throw 'Stopped the wrong process'}
  Wait-ForUpdateExit $player $FixtureDirectory $setup 1
  if(!$player.HasExited){throw 'Old process still running'}
  return
}
foreach($code in 0,1,2,3,4,5,6,7,8,99){
  $script:installationStarted=$false
  $mock=[pscustomobject]@{ExitCode=$code}
  $mock|Add-Member ScriptMethod WaitForExit {param($timeout) return $timeout -gt 0}
  try {
    Wait-ForSetupResult $mock
    if($code -ne 0){throw 'Setup failure ignored'}
  } catch {
    if($_.Exception.Message -ne ('Installer did not complete successfully: '+$code)){throw}
  }
  if($script:installationStarted -ne ($code -in @(0,4,5,6,99))){throw ('Wrong rollback policy for '+$code)}
}
$script:installationStarted=$false
$hung=[pscustomobject]@{ExitCode=0}
$hung|Add-Member ScriptMethod WaitForExit {param($timeout) return $false}
try {
  Wait-ForSetupResult $hung
  throw 'Setup timeout ignored'
} catch {if($_.Exception.Message -notlike 'Setup timed out*'){throw}}
if($script:installationStarted){throw 'Cannot rollback alongside a live installer'}
Write-Output 'PASS: Setup exit codes, pre-install failures and stalled installer.'
$normal=[pscustomobject]@{HasExited=$false}
$normal|Add-Member ScriptMethod WaitForExit {param($timeout) $this.HasExited=$true;return $true}
Wait-ForUpdateExit $normal 'unused' $null
if(!$normal.HasExited){throw 'Graceful exit not observed'}
$dir=Join-Path $env:TEMP ('BobTVUpdaterTests\exit-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $dir -Force|Out-Null
$exe=Join-Path $dir 'BobTV.exe'
Copy-Item -LiteralPath "$env:SystemRoot\System32\ping.exe" -Destination $exe
try {
  # Only the temporary loopback fixture is launched and stopped.
  $child=Start-Process -FilePath $exe -ArgumentList @('-n','40','127.0.0.1') -WindowStyle Hidden -PassThru
  & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $PSCommandPath -FixturePid $child.Id -FixtureDirectory $dir
  if($LASTEXITCODE -ne 0 -or !$child.HasExited){throw 'Exit fixture failed'}
  Write-Output 'PASS: graceful exit, early Setup failure, unrelated path protection and forced exit.'
} finally {
  if($child -and !$child.HasExited){$child.Kill();$null=$child.WaitForExit(5000)}
  Remove-Item -LiteralPath $exe -Force
  Remove-Item -LiteralPath $dir
}
