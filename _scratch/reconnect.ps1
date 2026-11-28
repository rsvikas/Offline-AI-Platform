$adb = "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"
$mdns = (& $adb mdns services 2>&1 | Out-String)
$line = ($mdns -split "`n" | Where-Object { $_ -match "_adb-tls-connect" } | Select-Object -First 1)
if ($line -match "(\d+\.\d+\.\d+\.\d+):(\d+)") {
    $ip = $Matches[1]
    $port = $Matches[2]
    Write-Output "connecting to ${ip}:${port}"
    (& $adb connect "${ip}:${port}" 2>&1) | Out-String | Write-Output
} else {
    Write-Output "no mdns service found"
}
Start-Sleep -Seconds 3
(& $adb devices 2>&1) | Out-String | Write-Output