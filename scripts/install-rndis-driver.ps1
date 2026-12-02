# Run ELEVATED. Installs ONLY the Windows Update driver matched to the Kindle's USB gadget (VID_0525 / PID_A4A2).
param([string]$Log = "$env:TEMP\inkdock-rndis-driver.txt")
Start-Transcript -Path $Log -Force | Out-Null
try {
    $s = New-Object -ComObject Microsoft.Update.Session
    $r = $s.CreateUpdateSearcher().Search("IsInstalled=0 and Type='Driver'")
    $coll = New-Object -ComObject Microsoft.Update.UpdateColl
    foreach ($u in $r.Updates) {
        if ($u.DriverHardwareID -match 'vid_0525&pid_a4a2') { Write-Output "selected: $($u.Title)"; if (-not $u.EulaAccepted) { $u.AcceptEula() }; $coll.Add($u) | Out-Null }
    }
    if ($coll.Count -eq 0) { Write-Output "RESULT: no matching driver offered (is the Kindle plugged in, in network mode?)"; exit 1 }
    $d = $s.CreateUpdateDownloader(); $d.Updates = $coll; $dl = $d.Download(); Write-Output "download result: $($dl.ResultCode)"
    $i = $s.CreateUpdateInstaller(); $i.Updates = $coll; $res = $i.Install()
    Write-Output "RESULT: install code $($res.ResultCode) (2 = success), reboot required: $($res.RebootRequired)"
} catch { Write-Output "RESULT: error: $($_.Exception.Message)" }
Stop-Transcript | Out-Null
