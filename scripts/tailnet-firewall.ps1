# Windows: let the Kindle reach the dashboard server over Tailscale, and nothing else. Run ELEVATED (run it yourself):
#   powershell -ExecutionPolicy Bypass -File scripts\tailnet-firewall.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\tailnet-firewall.ps1 -Remove
# The rule is scoped by ADDRESS (an interface-bound rule timed out on the cable link): inbound TCP <port>, local address =
# this PC's Tailscale address, remote = the Tailscale range. UNVERIFIED on a real PC.
param([int]$Port = 8443, [switch]$Remove)
$ErrorActionPreference = "Stop"
$name = "inkdock tailnet"
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Run this from an elevated PowerShell (Run as administrator)."; exit 1
}
Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if ($Remove) { Write-Host "removed the '$name' rule"; exit 0 }
# 100.64.0.0/10: first octet 100, second octet 64..127
$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $o = $_.IPAddress.Split('.'); $o[0] -eq '100' -and [int]$o[1] -ge 64 -and [int]$o[1] -le 127 } | Select-Object -First 1).IPAddress
if (-not $ip) { Write-Host "No Tailscale address found on this PC. Start Tailscale, sign in, and run this again."; exit 1 }
New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -LocalAddress $ip -RemoteAddress "100.64.0.0/10" -Profile Any | Out-Null
Write-Host "allowed inbound TCP $Port on $ip from the tailnet (rule '$name'). Limit WHICH tailnet devices may connect with the access rule in the Tailscale admin console."
