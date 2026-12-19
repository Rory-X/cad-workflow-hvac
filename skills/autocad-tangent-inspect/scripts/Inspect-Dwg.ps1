#Requires -Version 7.6
<# 在 PowerShell 7.6 / .NET 10 中本地只读盘点一个 DWG；不调用 AutoCAD、网络或写图 API。#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$Drawing,
    [ValidateNotNullOrEmpty()][string]$ReaderDll='CAD_WORKFLOW_ROOT\bin\ACadSharp.dll',
    [ValidateLength(0,80)][string]$FindText='',
    [switch]$Json
)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or [Environment]::Version.Major -ne 10) {throw '此版本仅针对 Windows 上的 PowerShell 7.6 / .NET 10 验证。'}
function Resolve-LocalInput([string]$InputPath,[string]$Suffix) {
    if ($InputPath -match '^(?:[\\/]{2}|[a-zA-Z]+:/{2})' -or $InputPath -match '(^|[\\/])[^\\/]*:[^\\/]|::') {throw '只接收本机磁盘文件。'}
    $item = Get-Item -LiteralPath $InputPath -ErrorAction Stop
    if ($item -isnot [IO.FileInfo] -or $item.Extension -ine $Suffix -or $item.FullName -notmatch '^[A-Za-z]:\\' -or $item.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) {throw "需要本地常规 $Suffix 文件。"}
    if ([IO.DriveInfo]::new($item.Directory.Root.FullName).DriveType -ne [IO.DriveType]::Fixed) {throw '只接收本机固定磁盘文件。'}
    $item.FullName
}
$file=Resolve-LocalInput $Drawing '.dwg'
$dll=Resolve-LocalInput $ReaderDll '.dll'
# SHA-256 固定为本机已验证所用的 ACadSharp 3.8.67 net10.0 构建，不从图纸目录查找其他依赖。
$expected='35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5'
$lib=[IO.File]::Open($dll, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
try {
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($lib)) -ne $expected) {throw 'ACadSharp DLL 版本或哈希不符，停止。请使用参考说明中同一 net10.0 构建。'}
    $existing=@([AppDomain]::CurrentDomain.GetAssemblies() | Where-Object {$_.GetName().Name -eq 'ACadSharp'})
    if ($existing.Count -gt 1 -or ($existing.Count -eq 1 -and $existing[0].Location -ine $dll)) {throw '该 PowerShell 进程已载入其他 ACadSharp。请在新的会话中重试。'}
    [System.Text.Encoding]::RegisterProvider([System.Text.CodePagesEncodingProvider]::Instance)
    if ($existing.Count -eq 0) { [void][Reflection.Assembly]::LoadFrom($dll) }
} finally { $lib.Dispose() }
$stream=[IO.File]::Open($file,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
$reader=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream))
    $stream.Position=0
    $header=[byte[]]::new(6)
    if ($stream.Read($header,0,6) -ne 6 -or [Text.Encoding]::ASCII.GetString($header) -notmatch '^AC10[0-9]{2}$') {throw '未识别的 DWG 文件头，不尝试继续解析。'}
    $stream.Position=0
    $reader=[ACadSharp.IO.DwgReader]::new($stream)
    $reader.Configuration.KeepUnknownEntities=$true
    $doc=$reader.Read()
    $types=[Collections.Generic.Dictionary[string,int]]::new([StringComparer]::Ordinal)
    $byLayer=@{}; $unlisted=@{}; $layers=@{}; $examples=@{}; $total=0; $nUnknown=0; $nTch=0
    $hits=[Collections.Generic.List[object]]::new(); $numHits=0
    foreach ($obj in $doc.Entities) {
        $total++
        $type=$obj.GetType().Name
        if (!$types.ContainsKey($type)) {$types.Add($type,0)}
        $types[$type]++
        $layer=[string]$obj.Layer.Name
        if (!$layer) {$layer='(无图层名)'}
        if (!$byLayer.ContainsKey($layer)) {$byLayer[$layer]=@{}}
        $byLayer[$layer][$type]++
        if ($FindText.Length -and $type -in 'TextEntity','MText') {
            $value=[string]$obj.Value
            if ($value.Contains($FindText,[StringComparison]::OrdinalIgnoreCase)) {
                $numHits++
                if ($hits.Count -lt 50) {
                    $pt=$obj.InsertPoint
                    $hits.Add([pscustomobject]@{text=$value.Substring(0,[Math]::Min(128,$value.Length));layer=$layer;handle=('{0:X}' -f $obj.Handle);x=[Math]::Round($pt.X,3);y=[Math]::Round($pt.Y,3)})
                }
            }
        }
        if ($obj -isnot [ACadSharp.Entities.UnknownEntity]) {continue}
        $nUnknown++
        $class=[string]$obj.DxfClass.DxfName
        if (!$class) { $class='UNIDENTIFIED' }
        if ($class -like 'TCH_*') {$nTch++}
        if (!$unlisted.ContainsKey($class)) {$layers[$class]=@{}; $examples[$class]=('{0:X}' -f $obj.Handle)}
        $unlisted[$class]++; $layers[$class][$layer]++
    }
    $rows=@(foreach ($k in ($unlisted.Keys | Sort-Object)) {
        [pscustomobject]@{className=$k;records=$unlisted[$k];exampleHandleHex=$examples[$k];layers=$layers[$k]}
    })
    $out=[pscustomobject][ordered]@{
        name=[IO.Path]::GetFileName($file); sha256=$hash; dwgVersion=[string]$doc.Header.Version
        reader='ACadSharp 3.8.67 / KeepUnknownEntities=True'; scope='模型空间顶层记录；未展开嵌套块、布局、外参。容错解析可漏读。'
        layerDefinitions=@($doc.Layers | ForEach-Object { $_.Name } | Sort-Object)
        textMatchCount=$numHits; textSample=$hits.ToArray();
        totalRecords=$total;unknownRecords=$nUnknown;tchRecords=$nTch
        recordTypes=$types; topLevelByLayer=$byLayer; unknownClasses=$rows
        caution='记录数不等于工程量；未解析天正几何、风量、尺寸、标高、设备型号或系统连接；应以天正原生对象和计算结果复核。'
    }
} finally {
    if ($null -ne $reader) {$reader.Dispose()}
    $stream.Dispose()
}
if($Json){[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $out | ConvertTo-Json -Depth 10} else {$out}
