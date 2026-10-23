param([switch]$HoldFinal)
$ErrorActionPreference='Stop'
$repo=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$root=Join-Path $repo '.task-tmp\progress-log-gui'
if(Test-Path -LiteralPath $root){throw 'Fixture directory already exists; inspect before reuse'}
$evidence=Join-Path $repo 'docs\evidence\progress-log-failure-20261023'
New-Item -ItemType Directory -Path $root,$evidence -Force|Out-Null
$source=Join-Path $repo 'assets\updater\progress_ui.ps1'
$text=[IO.File]::ReadAllText($source)
$sourceHash=(Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
# This observer runs only in a copied fixture. Production handlers stay unchanged.
$observer=@'
$observer=New-Object Windows.Forms.Timer
$observer.Interval=150
$observer.Add_Tick({
  if(Test-Path -LiteralPath (Join-Path $root 'close')){$form.Close();return}
  $current=[IO.File]::ReadAllText($statusPath)|ConvertFrom-Json
  if($script:lastPhase -ne $current.phase -or !$timer.Enabled){return}
  $capture=Join-Path $root ($current.phase+'.json')
  if(Test-Path -LiteralPath $capture){return}
  if($script:observedPhase -ne $current.phase){
    $script:observedPhase=$current.phase;$script:observedAt=[DateTime]::UtcNow;return
  }
  if(([DateTime]::UtcNow-$script:observedAt).TotalMilliseconds -lt 900){return}
  $form.Refresh()
  $bitmap=New-Object Drawing.Bitmap($form.Width,$form.Height)
  try{
    $form.DrawToBitmap($bitmap,(New-Object Drawing.Rectangle(0,0,$form.Width,$form.Height)))
    $bitmap.Save((Join-Path $root ($current.phase+'.png')),[Drawing.Imaging.ImageFormat]::Png)
  }finally{$bitmap.Dispose()}
  $snapshot=@{phase=$current.phase;phaseText=$phase.Text;detail=$detail.Text;
    note=$note.Text;progress=$bar.Value;style=[string]$bar.Style;openEnabled=$open.Enabled;
    visible=$form.Visible;timerEnabled=$timer.Enabled;width=$form.Width;height=$form.Height;
    clientWidth=$form.ClientSize.Width;clientHeight=$form.ClientSize.Height;
    dpi=$form.DeviceDpi;utc=[DateTime]::UtcNow.ToString('o')}
  [IO.File]::WriteAllText($capture,($snapshot|ConvertTo-Json -Compress))
})
$form.Add_Shown({$observer.Start()})
$form.Add_FormClosed({$observer.Stop();$observer.Dispose()})
'@
$marker='[void]$form.ShowDialog()'
if(($text.Split(@($marker),[StringSplitOptions]::None)).Count -ne 2){throw 'ShowDialog marker changed'}
$fixtureText=$text.Replace($marker,$observer+"`r`n"+$marker)
$records=@()
$previousCI=$env:CI
$previousCapture=$env:BOBTV_PROGRESS_CAPTURE_DIR
$child=$null; $lock=$null
function Assert([bool]$condition,[string]$message){if(!$condition){throw $message}}
try{
  $env:CI='false'
  Remove-Item Env:BOBTV_PROGRESS_CAPTURE_DIR -ErrorAction SilentlyContinue
  foreach($scenario in @('normal','exclusive-lock','directory-log')){
    $folder=Join-Path $root $scenario
    $app=Join-Path $folder 'empty-app'
    New-Item -ItemType Directory -Path $folder,$app -Force|Out-Null
    $script=Join-Path $folder 'progress_ui.ps1'
    [IO.File]::WriteAllText($script,$fixtureText,(New-Object Text.UTF8Encoding($true)))
    $log=Join-Path $folder 'progress-ui.log'
    if($scenario -eq 'exclusive-lock'){
      [IO.File]::WriteAllText($log,'')
      $lock=[IO.File]::Open($log,[IO.FileMode]::Open,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    }elseif($scenario -eq 'directory-log'){
      New-Item -ItemType Directory -Path $log|Out-Null
    }
    if($scenario -ne 'normal'){
      $blocked=$false
      try{Add-Content -LiteralPath $log -Value 'probe' -ErrorAction Stop}catch{$blocked=$true}
      Assert $blocked "$scenario did not actually block logging"
    }
    $statusFile=Join-Path $folder 'status-preview.json'
    function Set-State([string]$state,[int]$percent){
      $payload=@{phase=$state;version='fixture';runId='preview';workerPid=$PID;
        percent=$percent;message=('SIMULATED: '+$scenario+' / '+$state);
        receivedBytes=25000000;totalBytes=68000000}|ConvertTo-Json -Compress
      $temporary=$statusFile+'.tmp'
      [IO.File]::WriteAllText($temporary,$payload,(New-Object Text.UTF8Encoding($false)))
      for($attempt=0;$attempt -lt 30;$attempt++){
        try{
          if(Test-Path -LiteralPath $statusFile){[IO.File]::Replace($temporary,$statusFile,[NullString]::Value,$true)}
          else{[IO.File]::Move($temporary,$statusFile)}
          break
        }catch [IO.IOException]{
          if($attempt -eq 29){throw}
          Start-Sleep -Milliseconds 50
        }
      }
    }
    Set-State downloading 37
    $child=Start-Process powershell.exe -WindowStyle Hidden -PassThru -ArgumentList @(
      '-NoProfile','-NonInteractive','-STA','-ExecutionPolicy','Bypass','-File',('"'+$script+'"'),
      '-CurrentPid','99999999','-WorkerPid',"$PID",'-Version','fixture','-RunId','preview',
      '-AppDir',('"'+$app+'"')) -RedirectStandardError "$folder\stderr.log" -RedirectStandardOutput "$folder\stdout.log"
    foreach($state in @('downloading','verifying','backingUp','installing','installed','failed')){
      $percent=if($state -eq 'downloading'){37}elseif($state -eq 'installing'){68}else{100}
      Set-State $state $percent
      $snapshotFile=Join-Path $folder ($state+'.json')
      $deadline=[DateTime]::UtcNow.AddSeconds(15)
      while(!(Test-Path -LiteralPath $snapshotFile)){
        $child.Refresh()
        Assert (!$child.HasExited) "$scenario exited before rendering $state"
        if([DateTime]::UtcNow -gt $deadline){throw "$scenario timed out displaying $state"}
        Start-Sleep -Milliseconds 100
      }
      $snapshot=Get-Content -Raw -LiteralPath $snapshotFile|ConvertFrom-Json
      Assert ($snapshot.visible -and $snapshot.timerEnabled) "$scenario did not initialize real window/timer"
      Assert ($snapshot.phaseText.Length -gt 0 -and $snapshot.detail.Contains($scenario)) "$scenario missing state text"
      if($state -in @('downloading','installing','installed','failed')){
        Assert ($snapshot.progress -eq $percent) "$scenario incorrect $state progress"
      }
      if($state -in @('installed','failed')){Assert $snapshot.openEnabled "$scenario missing terminal action state"}
      $image=Join-Path $evidence ($scenario+'-'+$state+'.png')
      Copy-Item -LiteralPath (Join-Path $folder ($state+'.png')) -Destination $image -Force
      $records+=@{scenario=$scenario;state=$snapshot;image=[IO.Path]::GetFileName($image);logFailureVerified=($scenario -ne 'normal')}
      Write-Output "PASS: $scenario / $state, real window visible and timer running"
    }
    if($HoldFinal -and $scenario -eq 'directory-log'){
      Write-Output ('LIVE_FIXTURE: '+$folder)
      $deadline=[DateTime]::UtcNow.AddMinutes(4)
      while(!(Test-Path -LiteralPath (Join-Path $folder 'close'))){
        $child.Refresh();if($child.HasExited){break}
        if([DateTime]::UtcNow -gt $deadline){throw 'Live inspection time limit reached'}
        Start-Sleep -Milliseconds 300
      }
    }
    [IO.File]::WriteAllText((Join-Path $folder 'close'),'close fixture')
    Assert ($child.WaitForExit(10000)) "$scenario did not close cleanly"
    Assert ($child.ExitCode -eq 0) "$scenario returned failure exit code"
    Assert ([string]::IsNullOrWhiteSpace([IO.File]::ReadAllText("$folder\stderr.log"))) "$scenario produced stderr"
    if($scenario -eq 'normal'){
      Assert (([IO.File]::ReadAllText($log)).Contains('window_shown')) 'Normal Shown log missing'
    }
    if($lock){$lock.Dispose();$lock=$null}
    $child=$null
  }
  Assert ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -eq $sourceHash) 'Production source changed during GUI check'
  $result=@{sourceCommit=(git -C $repo rev-parse HEAD);sourceSHA256=$sourceHash;
    runtime='Windows PowerShell 5.1 STA';data='simulated; no updater or installer';
    scenarios=3;states=18;allWindowsExitedCleanly=$true;records=$records}
  [IO.File]::WriteAllText((Join-Path $evidence 'results.json'),($result|ConvertTo-Json -Depth 7))
  Write-Output 'PASS: 3 isolated windows, 18 rendered states, no stderr, clean exits'
}finally{
  if($child){$child.Refresh();if(!$child.HasExited){Stop-Process -Id $child.Id -Force}}
  if($lock){$lock.Dispose()}
  $env:CI=$previousCI; $env:BOBTV_PROGRESS_CAPTURE_DIR=$previousCapture
  $resolved=[IO.Path]::GetFullPath($root)
  $allowed=[IO.Path]::GetFullPath((Join-Path $repo '.task-tmp'))+[IO.Path]::DirectorySeparatorChar
  if(!$resolved.StartsWith($allowed,[StringComparison]::OrdinalIgnoreCase)){throw 'Unsafe cleanup path'}
  Remove-Item -LiteralPath $resolved -Recurse -Force
}
