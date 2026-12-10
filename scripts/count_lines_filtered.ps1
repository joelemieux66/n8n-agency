param(
    [string]$excludePattern = '\.(png|jpg|jpeg|gif|webp|pdf|zip|tar|gz|bmp|ico|woff|woff2|eot|ttf|otf|log)$'
)
$files = git ls-files | Where-Object { -not ($_ -match $excludePattern) }
$summary = @{}
$total = 0
foreach ($f in $files) {
    try {
        $text = Get-Content -Raw -Encoding UTF8 -ErrorAction Stop $f
    } catch {
        continue
    }
    $lines = ($text -split "\r?\n").Count
    $ext = [IO.Path]::GetExtension($f).ToLower()
    if ($ext -eq '') { $ext = '<no-ext>' }
    if (-not $summary.ContainsKey($ext)) { $summary[$ext] = @{files=0; lines=0} }
    $summary[$ext].files += 1
    $summary[$ext].lines += $lines
    $total += $lines
}
Write-Output "TOTAL_LINES_FILTERED:$total"
$summary.GetEnumerator() | Sort-Object -Property Value.lines -Descending | ForEach-Object {
    $k = $_.Name
    $v = $_.Value
    Write-Output "$k $($v.files) $($v.lines)"
}
