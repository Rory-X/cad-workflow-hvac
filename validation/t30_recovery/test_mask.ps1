# Read only synthetic byte arrays; the code under test is the exact hash-locked reader kernel.
$ErrorActionPreference='Stop'
$src=Join-Path $PSScriptRoot '../../tools/t30_recovery/inspect.ps1'
if (!(Test-Path -LiteralPath $src)){$src=Join-Path $PSScriptRoot '../t30_recovery/inspect.ps1'}
$buf=[IO.File]::ReadAllBytes($src)
if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($buf)) -cne 'E5C71E1221CB10FB5CA7C02B4D7EC12C858F68B3B6BD6501E4CEDFFD7BF0E12E'){throw 'unexpected source'}
$block=[regex]::Match([Text.Encoding]::UTF8.GetString($buf),'(?s)Add-Type -TypeDefinition @"\r?\n(.*?)\r?\n"@');if(!$block.Success){throw 'missing kernel'}
Add-Type -TypeDefinition $block.Groups[1].Value
function payload([int]$shift,[byte[]]$pointer,[int]$mutate=-1){
    $prefix='10111010'+'10011011'.Substring(0,$shift)
    $pad=if($shift){'01100101'.Substring(0,8-$shift)}else{''}
    $bits=$prefix+'1100000100000011';foreach($c in $pointer){$bits+=[Convert]::ToString($c,2).PadLeft(8,'0')};$bits+=$pad
    if($mutate -ge 0){$bits=$bits.Substring(0,$mutate)+$(if($bits[$mutate] -eq '0'){'1'}else{'0'})+$bits.Substring($mutate+1)}
    $len=$bits.Length/8;$ary=[byte[]]::new($len+3);$ary[0]=$len;$ary[2]=$bits.Length-$prefix.Length
    for($i=0;$i -lt $len;$i++){$ary[3+$i]=[Convert]::ToByte($bits.Substring(8*$i,8),2)}
    return ,$ary
}
$ok=0;$drift=0;$stop=0
foreach($s in 0..7){
 $source=payload $s @(0x50);$raw=[Ac1032Records]::Hatch($source,0,51,48,0);if(!$raw){throw 'null not seen'}
 foreach($v in @(@(0x51,7),@(0x52,0x23,0x45),@(0x53,1,2,3))){
   $dest=payload $s $v; $id=0;foreach($t in $v[1..($v.Length-1)]){$id=$id*256+$t}
   if([Ac1032Records]::Hatch($dest,0,51,48,$id) -cne $raw){throw 'masked pair'};$ok++
   foreach($m in (0..(7+$s))){$b=payload $s $v $m;if([Ac1032Records]::Hatch($b,0,51,48,$id) -ceq $raw){throw 'lost payload bit'};$drift++}
   if($s){$b=payload $s $v (($dest.Length-3)*8-1);if([Ac1032Records]::Hatch($b,0,51,48,$id) -ceq $raw){throw 'lost trailing bit'};$drift++}
   if([Ac1032Records]::Hatch($dest,0,51,48,0) -or [Ac1032Records]::Hatch($dest,0,51,47,$id)){throw 'wrong layer or owner accepted'};$stop+=2
 }
 foreach($bad in @(@(0x40),@(0x50,0x51,7),@(0x51,0),@(0x51),@(0x41,7))){$b=payload $s $bad;if([Ac1032Records]::Hatch($b,0,51,48,0)){throw 'unknown format accepted'};$stop++}
}
if($ok -ne 24 -or $drift -ne 297 -or $stop -ne 88){throw 'incomplete'}
@{passed=$true;alignment_cases=8;positive=$ok;changed_bits=$drift;malformed_or_wrong_identity=$stop;only_synthetic=$true}|ConvertTo-Json -Compress
