$adb = "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"
for ($i = 1; $i -le 12; $i++) {
    $mdns = (& $adb mdns services 2>&1 | Out-String)
    $line = ($mdns -split "`n" | Where-Object { $_ -match "_adb-tls-connect" } | Select-Object -First 1)
    if ($line -match "(\d+\.\d+\.\d+\.\d+):(\d+)") {
        $ep = "$($Matches[1]):$($Matches[2])"
        Write-Output "attempt ${i}: connecting to $ep"
        (& $adb connect $ep 2>&1) | Out-String | Write-Output
        Start-Sleep -Seconds 3
        $st = (& $adb get-state 2>&1 | Out-String).Trim()
        Write-Output "get-state: $st"
        if ($st -eq "device") { Write-Output "RECONNECTED"; exit 0 }
    } else {
        Write-Output "attempt ${i}: no mdns service advertised"
    }
    Start-Sleep -Seconds 10
}
Write-Output "NOT RECONNECTED after 12 attempts"