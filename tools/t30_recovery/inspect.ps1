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

# Per-record hash includes the original size/ref-length bytes and checksum. Do not emit raw DWG data.
Add-Type -TypeDefinition @"
using System;using System.Collections.Generic;using System.Security.Cryptography;
public static class Ac1032Records {
  public static Dictionary<string,string> Scan(byte[] data,Dictionary<ulong,long> source) {
    if (source.Count>300000 || data.Length>134217728) throw new ArgumentException("records");
    var rows=new List<KeyValuePair<ulong,long>>(source);rows.Sort((a,b)=>a.Value.CompareTo(b.Value));
    var result=new Dictionary<string,string>();int prev=0;
    foreach (var row in rows) {
      int start=checked((int)row.Value);int pos=start;
      if (start<prev || row.Key==0) throw new ArgumentException("overlap");
      int len=BitConverter.ToUInt16(data,pos);pos+=2;
      if((len&32768)!=0){int more=BitConverter.ToUInt16(data,pos);if(more>=32768)throw new ArgumentException("size");len=(len&32767)|(more<<15);pos+=2;}
      if(len<=0||len>8388608)throw new ArgumentException("length");
      long refs=0;for(int j=0;j<5;j++){byte ch=data[pos++];refs|=(long)(ch&127)<<(7*j);if((ch&128)==0)break;if(j==4)throw new ArgumentException("varint");}
      if(refs>8L*len)throw new ArgumentException("handles");
      int end=checked(pos+len);var stored=BitConverter.ToUInt16(data,end);int crc=0xc0c1;
      for(int i=start;i<end;i++){crc^=data[i];for(int j=0;j<8;j++)crc=((crc&1)==1?0xa001:0)^(crc>>1);}
      if(stored!=crc)throw new ArgumentException("CRC");prev=end+2;
      result.Add(row.Key.ToString("X"),Convert.ToHexString(SHA256.HashData(new ReadOnlySpan<byte>(data,start,prev-start))).ToLowerInvariant());
    }return result;
  }
  // Projection for simple block HATCH only. Owner (relative), one layer hard pointer, then padding.
  // Other formats intentionally receive no masked proof, including reactors/extra references.
  public static string Hatch(byte[] data,long offset,ulong handle,ulong owner,ulong layer) {
    int p=checked((int)offset);int n=BitConverter.ToUInt16(data,p);p+=2;
    if(n==0||n>=32768)return "";int bits=data[p++];if(bits<16||bits>=128||bits>=n*8)return "";
    int begin=8*n-bits;int nb=bits/8;int shift=begin%8;int loc=p+begin/8;
    var refs=new byte[nb];for(int j=0;j<nb;j++){int v=data[loc+j]<<shift;if(shift>0)v|=data[loc+j+1]>>(8-shift);refs[j]=(byte)v;}
    int a=refs[0]&15; if(a<1||a>8||a+2>refs.Length||refs[1]==0)return "";
    ulong step=0;for(int j=1;j<=a;j++)step=(step<<8)|refs[j];
    if(!((refs[0]>>4==12&&handle>owner&&handle-owner==step)||(refs[0]>>4==10&&owner>handle&&owner-handle==step)))return "";
    int b=refs[1+a]&15;if((refs[a+1]>>4)!=5||b>8||2+a+b!=nb||(b>0&&refs[a+2]==0))return "";
    ulong x=0;for(int j=0;j<b;j++)x=(x<<8)|refs[a+2+j];if(x!=layer)return "";
    int len=n-b-1;var v2=data.AsSpan(p,len).ToArray();int last=(begin+(a+1)*8)/8;
    if(shift!=0){int mask=(1<<(8-shift))-1;v2[last]=(byte)((v2[last]&~mask)|(data[p+n-1]&mask));}
    return begin.ToString()+":"+Convert.ToHexString(SHA256.HashData(v2)).ToLowerInvariant();
  }
}
"@
$stream=[IO.File]::Open($Drawing,'Open','Read','Read');$r=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
    if($hash -cne $Fingerprint){throw 'hash'}
    $stream.Position=0;$magic=[byte[]]::new(6);if($stream.Read($magic,0,6) -ne 6 -or [Text.Encoding]::ASCII.GetString($magic) -cne 'AC1032'){throw 'AC1032 only'}
    $stream.Position=0;$r=[ACadSharp.IO.DwgReader]::new($stream);$r.Configuration.KeepUnknownEntities=$true;$r.Configuration.KeepUnknownNonGraphicalObjects=$true;$r.Configuration.CrcCheck=$true
    $doc=$r.Read();$rt=$r.GetType();$flags=[Reflection.BindingFlags]'Public,NonPublic,Instance,DeclaredOnly';$hdr=$rt.GetField('_fileHeader',$flags).GetValue($r)
    if($hdr.AcadVersion -ne 'AC1032' -or $hdr.SecurityType -ne 0 -or $hdr.VbaProjectAddr -ne 0 -or $doc.Entities.Count -gt 150000 -or $doc.BlockRecords.Count -gt 15000 -or $doc.Layers.Count -gt 12000 -or $hdr.Descriptors['AcDb:AcDbObjects'].CompressedSize -gt 134217728){throw 'bounds or security'}
    $map=$rt.GetMethod('readHandles',$flags).Invoke($r,$null);$sec=$rt.GetMethod('getSectionStream',$flags).Invoke($r,@('AcDb:AcDbObjects'));$buf=$sec.Stream.ToArray();$digests=[Ac1032Records]::Scan($buf,$map)
    $builder=$rt.GetField('_builder',$flags).GetValue($r);$templates=$builder.GetType().BaseType.GetField('templatesMap',$flags).GetValue($builder)
    if(!$templates -or $templates.Count -gt 300000){throw 'template count'}
    $et=$rt.Assembly.GetType('ACadSharp.IO.Templates.CadEntityTemplate');$blocks=[Collections.Generic.List[object]]::new();$layers=[Collections.Generic.List[object]]::new();$rows=[Collections.Generic.List[object]]::new()
    $lc=0;$sum=0;$chars=0;$ins=@{};$refs=0;$members=[Collections.Generic.Dictionary[uint64,uint64]]::new()
    foreach($l in $doc.Layers){if(!$l.Name -or $l.Name.Length -gt 512){throw 'layer'};$layers.Add(@($l.Handle.ToString('X'),[string]$l.Name,[int]$l.Flags,[bool]$l.IsOn,[bool]$l.PlotFlag))}
    foreach($b in $doc.BlockRecords){
        $bh=$b.Handle;$head=$templates[$bh];if(!$head -or ![object]::ReferenceEquals($b,$head.CadObject) -or $b.Name.Length -gt 512){throw 'block identity'}
        $bhx=$bh.ToString('X');$space=if($bh -eq $doc.ModelSpace.Handle){'model'}elseif($b.Layout){'paper'}else{'definition'}
        $rc=0;foreach($ih in $head.InsertHandles){$rc++;$refs++;if($refs -gt 200000){throw 'ref budget'}}
        $ext=([bool]([int]$b.Flags -band 60) -or ![string]::IsNullOrEmpty($b.BlockEntity.XRefPath) -or $b.IsUnloaded)
        $blocks.Add(@($bhx,[string]$b.Name,$space,$b.Entities.Count,$rc,[bool]$ext))
        foreach($o in $b.Entities){$sum++;if($sum -gt 250000){throw 'size'};$members.Add($o.Handle,$bh)
            if($o -is [ACadSharp.Entities.Insert]){$key=$o.Block.Handle.ToString('X');$ins[$key]++}
        }
    }
    foreach($item in $templates.GetEnumerator()){
        $t=$item.Value;if(-not ($t -is $et)){continue};$o=$t.CadObject;$h=$o.Handle
        if(!$h -or $item.Key -ne $h -or !$map.ContainsKey($h)){throw 'unknown handle'}
        $owner=if($o.Owner -and $o.Owner.Handle){$o.Owner.Handle.ToString('X')}else{''}
        $main=$members.ContainsKey($h);if($main -and $members[$h] -ne $o.Owner.Handle){throw 'ownership mismatch'}
        $ly=if($null -eq $t.LayerHandle){''}else{$t.LayerHandle.ToString('X')};$resolved=if($o.Layer -and $o.Layer.Handle){$o.Layer.Handle.ToString('X')}else{''}
        $cl=if($o -is [ACadSharp.Entities.UnknownEntity]){[string]$o.DxfClass.DxfName}else{[string]$o.ObjectName};if(!$cl){$cl=$o.GetType().Name};$chars+=$cl.Length;if($cl.Length -gt 200 -or $chars -gt 5500000){throw 'text limit'}
        $sig='';if($main -and $o -is [ACadSharp.Entities.Hatch] -and $t.EntityMode -eq 0 -and $null -ne $t.LayerHandle -and $t.OwnerHandle -eq $o.Owner.Handle -and $o.Reactors.Count -eq 0){$sig=[Ac1032Records]::Hatch($buf,$map[$h],$h,$o.Owner.Handle,$t.LayerHandle)}
        $rows.Add(@($h.ToString('X'),$cl,$owner,$ly,$resolved,[bool]$main,$sig));if($main){$lc++}
    }
    if($sum -ne $lc){throw 'missing block entity'}
    $stream.Position=0;if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'changed'}
    @{sha256=$hash;version='AC1032';units=[string]$doc.Header.InsUnits;fingerprint=[string]$doc.Header.FingerPrintGuid;top=$doc.Entities.Count;blocks=$blocks;incoming=$ins;layers=$layers;rows=$rows;digests=$digests} |ConvertTo-Json -Depth 7 -Compress -WarningAction Stop
} finally {if($null -ne $r){$r.Dispose()};$stream.Dispose()}
