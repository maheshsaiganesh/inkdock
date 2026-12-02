# Run ELEVATED, with the Kindle plugged in and in USB-network mode.
# Gives the Kindle's USB network adapter the fixed address 192.168.15.200 (what the firmware expects),
# marks it Public (the same profile scripts\wired-lockdown.ps1 uses; the rule below is -Profile Any), and opens ONE firewall rule: TCP 8443/18443 from the Kindle (192.168.15.244) only.
$ErrorActionPreference = "Stop"
$ad = Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'RNDIS|Remote NDIS|Linux|USB Ethernet' -and $_.Status -ne 'Not Present' } | Select-Object -First 1
if (-not $ad) {
    $g = Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_0525&PID_A4A2' } | Select-Object -First 1
    if ($g) {
        Write-Host "The Kindle is connected in network mode, but Windows bound the wrong driver: '$($g.FriendlyName)'."
        Write-Host "Fix once: Device Manager > Ports > that device > Update driver > Browse my computer > Let me pick from a list >"
        Write-Host "  untick 'Show compatible hardware' > Network adapters > Microsoft > Remote NDIS Compatible Device. Then run this again."
    } else { Write-Host "No USB network adapter found. Is the Kindle in network mode and plugged in?" }
    Get-NetAdapter | Format-Table Name, InterfaceDescription, Status; exit 1 }
Write-Host "Adapter: $($ad.Name) ($($ad.InterfaceDescription))"
Get-NetIPAddress -InterfaceIndex $ad.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -ne '192.168.15.200' } | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
if (-not (Get-NetIPAddress -InterfaceIndex $ad.ifIndex -IPAddress 192.168.15.200 -ErrorAction SilentlyContinue)) {
    New-NetIPAddress -InterfaceIndex $ad.ifIndex -IPAddress 192.168.15.200 -PrefixLength 24 | Out-Null
}
Set-NetConnectionProfile -InterfaceIndex $ad.ifIndex -NetworkCategory Public -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName "inkdock Kindle USB" -ErrorAction SilentlyContinue
# Scoped by ADDRESS only (this PC's 192.168.15.200 <- the Kindle's 192.168.15.244). Do not tie it to the adapter:
# each time the Kindle switches USB modes Windows may treat the adapter as a new interface, which silently stops the rule matching.
New-NetFirewallRule -DisplayName "inkdock Kindle USB" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8443,18443 `
    -LocalAddress 192.168.15.200 -RemoteAddress 192.168.15.244 -Profile Any | Out-Null
Write-Host "Done. Kindle should answer: ping 192.168.15.244"
Write-Host "If you use scripts\wired-lockdown.ps1, run it again now: a re-enumerated adapter loses its unbound sharing/discovery components."
