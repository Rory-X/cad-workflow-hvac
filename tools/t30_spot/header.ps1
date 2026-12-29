param([Parameter(Mandatory)][string]$Drawing,[Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$Fingerprint)
$ErrorActionPreference='Stop'
$abs=[IO.Path]::GetFullPath($Drawing)
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
$samples = if ($env:CAD_WF_SELECTED_TANGENT -match '^[a-zA-Z]:\\.+') {
    Join-Path $env:CAD_WF_SELECTED_TANGENT 'Samples\'
}
if($Drawing.Replace('/','\') -ne $abs -or -not $abs.EndsWith('.dwg',[StringComparison]::OrdinalIgnoreCase) -or $abs.Substring(2).Contains(':') -or -not (@("$workflowRoot\inbox\","$workflowRoot\runs\","$workflowRoot\projects\SampleProject\","$workflowRoot\validation\t30_h13\20261213-verified\DWG\",$samples) | Where-Object {$_ -and $abs.StartsWith($_,[StringComparison]::OrdinalIgnoreCase)})){throw 'unsupported path'}
$item=Get-Item -LiteralPath $abs
if($item.Length -gt 64MB -or $item.Length -lt 64){throw 'file size'}
while($item){if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'junction'};if($item.PSIsContainer){$item=$item.Parent}else{$item=$item.Directory}}
# Emits only data. Never writes, executes input, initializes AutoCAD or loads third-party files from DWG folders.
$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
[Threading.Thread]::CurrentThread.CurrentCulture=[Globalization.CultureInfo]::InvariantCulture
$dll=Join-Path $workflowRoot 'bin\ACadSharp.dll'
$expected='35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5'
$lib=[IO.File]::Open($dll,'Open','Read','Read')
try {
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($lib)) -ne $expected){throw 'reader'}
    [Text.Encoding]::RegisterProvider([Text.CodePagesEncodingProvider]::Instance)
    [void][Reflection.Assembly]::LoadFrom($dll)
} finally {$lib.Dispose()}


# Additional version hints. CAD variable names are constants; no COM, drawing text, paths from data, writes or time conversion to user dates.
$stream=[IO.File]::Open($Drawing,'Open','Read','Read');$reader=$null
try {
  $key=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
  if($key -cne $Fingerprint){throw 'hash'}
  $stream.Position=0;$reader=[ACadSharp.IO.DwgReader]::new($stream);$h=$reader.ReadHeader()
  if ($h.Version -ne 'AC1032' -or $h.InsUnits.ToString() -notin @('Unitless','Millimeters')){ throw 'header type' }
  $rec=@{key=$key;units=$h.InsUnits.ToString();family=$h.FingerPrintGuid;TDUCREATE=$h.CreateDateTime.ToOADate()+2415018.5;TDUUPDATE=$h.UpdateDateTime.ToOADate()+2415018.5}
  foreach($item in @(@('INSBASE',$h.ModelSpaceInsertionBase),@('EXTMIN',$h.ModelSpaceExtMin),@('EXTMAX',$h.ModelSpaceExtMax))){$v=$item[1];$rec[$item[0]]=@([double]$v.X,[double]$v.Y,[double]$v.Z)}
  $stream.Position=0;if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $key){throw 'changed'}
  $rec | ConvertTo-Json -Depth 5 -Compress -WarningAction Stop
} finally {if($null -ne $reader){$reader.Dispose()};$stream.Dispose()}
