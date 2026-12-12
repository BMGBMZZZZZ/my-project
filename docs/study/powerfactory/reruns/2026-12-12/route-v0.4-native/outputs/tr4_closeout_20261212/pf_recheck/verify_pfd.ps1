# Run under PowerShell 7. Compare archived PFD bytes to the explicit package hash from earlier logs.
$ErrorActionPreference = 'Stop'
$base = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$fields = 'imported_sha256','pfd_sha256','package_sha256','package_sha','file_sha256','sha256'
$rows = foreach ($folder in Get-ChildItem -LiteralPath $base -Directory -Filter 'tr4_*_20261211' | Sort-Object Name) {
    foreach ($pfd in Get-ChildItem -LiteralPath $folder.FullName -Recurse -File -Filter '*.pfd' | Sort-Object FullName) {
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $pfd.FullName).Hash.ToLowerInvariant()
        $matchesByHash = @()
        $related = @()
        $notes = @()
        foreach ($log in Get-ChildItem -LiteralPath $pfd.DirectoryName -File -Filter '*reimport*.json') {
            $data = Get-Content -LiteralPath $log.FullName -Encoding utf8 -Raw | ConvertFrom-Json -AsHashtable
            $related += $log.Name
            foreach ($key in $fields) {
                if ($data[$key] -eq $hash) { $matchesByHash += ($log.Name + ' # ' + $key) }
            }
        }
        if ($matchesByHash.Count -gt 0) { $status='历史回导记录摘要一致' }
        else {
            $status='缺同目录回导摘要'
            foreach ($log in Get-ChildItem -LiteralPath $pfd.DirectoryName -File -Filter '*.json') {
                if (Select-String -LiteralPath $log.FullName -Pattern $hash -SimpleMatch -Quiet) { $notes += $log.Name }
            }
            if ($notes.Count -gt 0) { $status='仅同目录交付或导出摘要一致' }
        }
        [pscustomobject][ordered]@{
            file=[System.IO.Path]::GetRelativePath($base,$pfd.FullName).Replace('\','/')
            bytes=$pfd.Length
            sha256=$hash
            status=$status
            reimport_hash_field=$matchesByHash -join ' | '
            reimport_logs_in_same_dir=$related -join ' | '
            other_hash_matches=$notes -join ' | '
        }
    }
}
if ($rows.Count -eq 0) { throw 'No archived PFD files found.' }
$rows | Export-Csv -LiteralPath (Join-Path $PSScriptRoot 'pfd_integrity.csv') -NoTypeInformation -Encoding utf8BOM
$rows | Group-Object -Property status | Format-Table Count,Name
$rows | Where-Object status -ne '历史回导记录摘要一致' | Format-Table file,status
