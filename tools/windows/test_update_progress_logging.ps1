$ErrorActionPreference='Stop'
$repo=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$source=Join-Path $repo 'assets\updater\progress_ui.ps1'
$tokens=$null; $parseErrors=$null
$ast=[Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText($source),[ref]$tokens,[ref]$parseErrors)
if($parseErrors.Count){throw ($parseErrors | Out-String)}
function Assert([bool]$condition,[string]$message){if(!$condition){throw $message}}
$logFunction=$ast.Find({param($node)
  $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Log'
},$true)
Assert ($null -ne $logFunction) 'Production Log function missing'
Invoke-Expression $logFunction.Extent.Text
function Get-Handler([string]$name){
  $node=$ast.Find({param($candidate)
    $candidate -is [Management.Automation.Language.InvokeMemberExpressionAst] -and
      $candidate.Member.Value -eq $name
  },$true)
  Assert ($null -ne $node) "Production $name handler missing"
  return $node.Arguments[0].ScriptBlock.GetScriptBlock()
}
$shown=Get-Handler 'Add_Shown'
$tick=Get-Handler 'Add_Tick'
$tempParent=Join-Path $repo '.task-tmp'
$parentExisted=Test-Path -LiteralPath $tempParent
$root=Join-Path $tempParent ('progress-logging-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root -Force|Out-Null
$previousCI=$env:CI
try{
  $env:CI='false'
  $uiLog=Join-Path $root 'progress-ui.log'
  Log 'first'; Log 'second'
  $lines=@([IO.File]::ReadAllLines($uiLog))
  Assert ($lines.Count -eq 2) 'Successful logging must append two lines'
  Assert ($lines[0] -match '^\d{4}-\d{2}-\d{2}T\S+Z first$') 'UTC timestamp or first message missing'
  Assert ($lines[1] -match 'Z second$') 'Second append missing'
  Write-Output 'PASS: timestamped log append'

  $RunId='logging-regression'; $Version='test'; $WorkerPid=$PID
  $statusPath=Join-Path $root 'status.json'
  $timer=New-Object PSObject -Property @{Starts=0}
  $timer | Add-Member ScriptMethod Start {$this.Starts++}
  $phase=New-Object PSObject -Property @{Text=''}
  $detail=New-Object PSObject -Property @{Text=''}
  $note=New-Object PSObject -Property @{Text=''}
  $bar=New-Object PSObject -Property @{Style='Marquee';Value=0}
  $open=New-Object PSObject -Property @{Enabled=$false}
  function Assert-Handlers([string]$scenario){
    $before=$timer.Starts
    . $shown
    Assert ($timer.Starts -eq $before+1) "$scenario prevented timer startup"
    foreach($state in @('installing','installed','failed')){
      $script:lastPhase=''; $script:finishedAt=$null
      $bar.Value=0; $open.Enabled=$false; $detail.Text=''
      $payload=@{runId=$RunId;version=$Version;workerPid=$WorkerPid;
        phase=$state;percent=100;message=('state-'+$state)} | ConvertTo-Json -Compress
      [IO.File]::WriteAllText($statusPath,$payload)
      . $tick
      Assert ($detail.Text -eq 'state-'+$state) "$scenario lost $state detail"
      Assert ($bar.Value -eq 100) "$scenario interrupted $state progress"
      if($state -in @('installed','failed')){
        Assert $open.Enabled "$scenario interrupted $state action state"
        Assert ($note.Text.Length -gt 0) "$scenario lost $state feedback"
      }
      if($state -eq 'installed'){
        Assert ($null -ne $script:finishedAt) "$scenario interrupted completion bookkeeping"
      }
    }
    Assert ($ErrorActionPreference -eq 'Stop') "$scenario changed caller error policy"
    Write-Output "PASS: $scenario preserves Shown and three status stages"
  }
  Assert-Handlers 'normal log'
  $lock=[IO.File]::Open($uiLog,[IO.FileMode]::Open,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
  try{Assert-Handlers 'exclusive log lock'}finally{$lock.Dispose()}
  $uiLog=$root
  Assert-Handlers 'directory as log destination'
  $uiLog=Join-Path $root 'progress-ui.log'
  function Add-Content {throw (New-Object IO.IOException('Injected stream write failure'))}
  try{Assert-Handlers 'stream write exception'}finally{Remove-Item Function:Add-Content}
  function Add-Content {[CmdletBinding()]param([string]$LiteralPath,[string]$Value,[string]$Encoding)
    Write-Error 'Injected nonterminating write failure'
  }
  try{Assert-Handlers 'nonterminating write error'}finally{Remove-Item Function:Add-Content}
}finally{
  $env:CI=$previousCI
  $resolved=[IO.Path]::GetFullPath($root)
  $allowed=[IO.Path]::GetFullPath($tempParent)+[IO.Path]::DirectorySeparatorChar
  if(!$resolved.StartsWith($allowed,[StringComparison]::OrdinalIgnoreCase)){throw 'Unsafe fixture cleanup path'}
  Remove-Item -LiteralPath $resolved -Recurse -Force
  if(!$parentExisted -and !(Get-ChildItem -LiteralPath $tempParent -Force | Select-Object -First 1)){
    Remove-Item -LiteralPath $tempParent
  }
}
