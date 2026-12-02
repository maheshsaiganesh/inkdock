# Windows: stop the Kindle's USB-cable network from reaching anything on this PC except the dashboard server.
# Run in an ELEVATED PowerShell:  powershell -ExecutionPolicy Bypass -File scripts\wired-lockdown.ps1     (UNVERIFIED on hardware)
# 1) the cable adapter becomes a *Public* network (Windows blocks nearly all inbound there by default),
# 2) file/printer sharing, SMB client, LLDP/discovery and IPv6 are unbound from that adapter only,
# 3) the existing address-scoped rule (192.168.15.244 -> 192.168.15.200:8443, created by wired-setup.ps1) remains the only way in.
$ip = "192.168.15.200"
$a = Get-NetIPAddress -IPAddress $ip -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $a) { Write-Host "No adapter has $ip yet: put the Kindle in network mode (tap InkDock) first."; exit 1 }
$idx = $a.InterfaceIndex; $name = $a.InterfaceAlias
Set-NetConnectionProfile -InterfaceIndex $idx -NetworkCategory Public
foreach ($c in "ms_server", "ms_msclient", "ms_lltdio", "ms_rspndr", "ms_tcpip6") { Disable-NetAdapterBinding -Name $name -ComponentID $c -ErrorAction SilentlyContinue }
Set-NetIPInterface -InterfaceIndex $idx -Forwarding Disabled -ErrorAction SilentlyContinue
Write-Host "Locked down '$name': Public profile, sharing/discovery/IPv6 unbound, forwarding off."
Get-NetFirewallRule -DisplayName "*inkdock*" -ErrorAction SilentlyContinue | Format-Table DisplayName, Enabled, Direction, Action
