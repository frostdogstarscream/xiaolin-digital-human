param(
    [Parameter(Mandatory=$true)][ValidateRange(4,3600)][int]$Seconds,
    [Parameter(Mandatory=$true)][ValidateRange(1,65535)][int]$InterfaceIndex
)
$ErrorActionPreference = 'Stop'
$interfaces = @([System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
    Where-Object { $_.NetworkInterfaceType -eq 'Wireless80211' -and $_.OperationalStatus -eq 'Up' -and
        $_.GetIPProperties().GetIPv4Properties().Index -eq $InterfaceIndex })
if ($interfaces.Count -ne 1) { throw 'Wireless interface not identified' }
$device = $interfaces[0]
$stack = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
$intervalMs = 40
$clock = [Diagnostics.Stopwatch]::StartNew()
$startCpu = [Diagnostics.Process]::GetCurrentProcess().TotalProcessorTime.TotalMilliseconds
$deadline = 0
[Console]::WriteLine("wlan2,$InterfaceIndex,$Seconds,$intervalMs")
do {
    $stats = $device.GetIPv4Statistics()
    $udp = $stack.GetUdpIPv4Statistics()
    $now = $clock.ElapsedMilliseconds
    $utc = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    [Console]::WriteLine(('{0},{1},{2},{3},{4},{5},{6},{7}' -f $utc,$now,$stats.BytesReceived,
        $stats.UnicastPacketsReceived,$stats.IncomingPacketsDiscarded,$stats.IncomingPacketsWithErrors,
        $udp.DatagramsReceived,$udp.IncomingDatagramsWithErrors))
    $deadline = [Math]::Max([long]($deadline+$intervalMs), [long]($now+5))
    $remaining = $deadline - $clock.ElapsedMilliseconds
    if ($remaining -gt 0) { [Threading.Thread]::Sleep([int]$remaining) }
} while ($now -lt 1000*$Seconds)
$cpu = [Diagnostics.Process]::GetCurrentProcess().TotalProcessorTime.TotalMilliseconds - $startCpu
[Console]::WriteLine(("end,{0}" -f [long]$cpu))
