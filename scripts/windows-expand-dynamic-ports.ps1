<#
.SYNOPSIS
    Expands Windows IPv4 TCP & UDP dynamic ephemeral port ranges from 16,384 to 49,152.
.DESCRIPTION
    Helps prevent Windows Tcpip Event ID 4231 / 4266 (ephemeral port exhaustion) during
    brief ISP outages, high-concurrency browsing, or heavy TUN traffic bursts.
    Requires an elevated (Administrator) PowerShell session.
#>
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'

Write-Host "Current dynamic port ranges:"
netsh int ipv4 show dynamicport tcp
netsh int ipv4 show dynamicport udp

Write-Host "`nExpanding TCP & UDP IPv4 dynamic port pools to start=16384 num=49152 (16384-65535)..."
netsh int ipv4 set dynamicport tcp start=16384 num=49152
netsh int ipv4 set dynamicport udp start=16384 num=49152

Write-Host "`nVerified updated ranges:"
netsh int ipv4 show dynamicport tcp
netsh int ipv4 show dynamicport udp
