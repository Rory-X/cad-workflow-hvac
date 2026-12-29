# Inventory only. Never write a DWG or activate a CAD application.
#Requires -Version 7.6
param([Parameter(Mandatory)][string]$Drawing,
      [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$Fingerprint)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$dll = Join-Path (Split-Path $PSScriptRoot -Parent) 'bin/ACadSharp.dll'
foreach ($path in @($dll,$Drawing)) {
    $item = Get-Item -LiteralPath $path
    if ($item.FullName -ne $path -or $item.Length -gt 100MB) { throw 'path or size' }
    while ($item) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }
        $item = if ($item.PSIsContainer) { $item.Parent } else { $item.Directory }
    }
}
$lib = [IO.File]::Open($dll,'Open','Read','Read')
try {
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($lib)) -cne
        '35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5') { throw 'reader' }
    [Text.Encoding]::RegisterProvider([Text.CodePagesEncodingProvider]::Instance)
    [void][Reflection.Assembly]::LoadFrom($dll)
} finally { $lib.Dispose() }
$stream = [IO.File]::Open($Drawing,'Open','Read','Read')
$reader = $null
try {
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $Fingerprint) {
        throw 'drawing changed'
    }
    $stream.Position = 0
    $reader = [ACadSharp.IO.DwgReader]::new($stream)
    $reader.Configuration.KeepUnknownEntities = $true
    $doc = $reader.Read()
    $refs = [Collections.Generic.List[string]]::new()
    $issues = [Collections.Generic.HashSet[string]]::new()
    $native = [ordered]@{}
    $blocks = [ordered]@{}
    # Match the pinned t30_labels reader: compare raw and resolved reactor handles.
    $flags = [Reflection.BindingFlags]'Public,NonPublic,Instance,DeclaredOnly'
    $builder = $reader.GetType().GetField('_builder',$flags).GetValue($reader)
    $templates = $builder.GetType().BaseType.GetField('templatesMap',$flags).GetValue($builder)
    if (!$templates -or $templates.Count -gt 500000) { throw 'template budget' }
    $reactors = [ordered]@{}
    $count = 0
    if ($doc.Header.InsUnits.ToString() -ne 'Millimeters') { [void]$issues.Add('units') }
    foreach ($block in $doc.BlockRecords) {
        $path = [string]$block.BlockEntity.XRefPath
        if ($path) { $refs.Add($path) }
        elseif ([int]$block.Flags -band 12) { [void]$issues.Add('missing_xref_path') }
        if ($block.IsUnloaded) { [void]$issues.Add('unloaded_xref') }
        $blocks.Add($block.Handle.ToString('X'),@([string]$block.Name,[int]$block.Flags,$block.Entities.Count))
        foreach ($obj in $block.Entities) {
            if (++$count -gt 150000) { throw 'entity budget' }
            $template = $templates[$obj.Handle]
            if (!$template -or ![object]::ReferenceEquals($template.CadObject,$obj)) { throw 'object mapping' }
            if ($template.ReactorsHandles.Count -gt 256 -or $obj.Reactors.Count -gt 256) { throw 'reactor budget' }
            if ($template.ReactorsHandles.Count -or $obj.Reactors.Count) {
                $raw = @($template.ReactorsHandles | ForEach-Object { $_.ToString('X') } | Sort-Object)
                $resolved = @($obj.Reactors | ForEach-Object { $_.Handle.ToString('X') } | Sort-Object)
                if (($raw -join ',') -cne ($resolved -join ',')) { [void]$issues.Add('unresolved_reactor') }
                $reactors.Add($obj.Handle.ToString('X'),$raw)
            }
            $type = $obj.GetType().Name
            if ($type -eq 'UnknownEntity') { $type = [string]$obj.DxfClass.DxfName }
            if ($type -like 'TCH_*') {
                $native.Add($obj.Handle.ToString('X'),$type)
            } elseif (!$type -or $obj.GetType().Name -eq 'UnknownEntity' -or $type -match 'Proxy') {
                [void]$issues.Add('unknown_or_proxy')
            } elseif ($type -match 'OLE|RasterImage|Underlay|Dgn|Pdf|Dwf|PointCloud') {
                [void]$issues.Add('external_content')
            }
        }
    }
    foreach ($key in $doc.RootDictionary.EntryNames) {
        if ($key -match 'VBA|DATALINK|EXTERNALREFERENCE') { [void]$issues.Add('external_dictionary') }
    }
    if (@($doc.ImageDefinitions | Where-Object { $_ -ne $null }).Count -or
        @($doc.PdfDefinitions | Where-Object { $_ -ne $null }).Count) { [void]$issues.Add('image_or_pdf') }
    @{
        sha256=$Fingerprint; version=[string]$doc.Header.Version; xrefs=$refs; issues=@($issues)
        layers=@($doc.Layers | ForEach-Object { $_.Name }); blocks=$blocks; native=$native; entities=$count; reactors=$reactors; model=$doc.ModelSpace.Handle.ToString('X')
    } | ConvertTo-Json -Compress -Depth 7 -WarningAction Stop
} finally {
    if ($reader) { $reader.Dispose() }
    $stream.Dispose()
}
