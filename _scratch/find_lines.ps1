$f = Get-Content 'C:\dev\Offline-AI-Platform\core\database\src\main\java\com\offlineai\platform\core\database\DocumentRepository.kt' -Raw
$lines = $f -split "`r?`n"
$i = 0
foreach ($line in $lines) {
    $i++
    if ($line -match 'searchKeywords|Log\.d|results\.map|top=|firstOrNull') {
        Write-Output "$i : $line"
    }
}
