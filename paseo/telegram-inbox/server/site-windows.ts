import {execFile} from "node:child_process";
import {join} from "node:path";
import {promisify} from "node:util";
import {z} from "zod";

const execute=promisify(execFile);
const scan=String.raw`
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$unreadable=@()
$packages=@()
$roots=@('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
  'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
  'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
  'HKCU:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')
foreach ($key in $roots) {
  try {
    if (Test-Path -LiteralPath $key) {
      $packages+=@(Get-ItemProperty -Path "$key\*" | Where-Object DisplayName |
        Select-Object DisplayName,DisplayVersion)
    }
  } catch {$unreadable+='packages'}
}
$services=@()
try {$services=@(Get-ChildItem -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services' -Name)}
catch {$unreadable+='services'}
$workers=@()
try {$workers=@(Get-Process | Select-Object -ExpandProperty ProcessName)}
catch {$unreadable+='processes'}
$featureNames=@('HypervisorPlatform','VirtualMachinePlatform','Microsoft-Hyper-V-All','Microsoft-Windows-Subsystem-Linux')
$features=@()
$featureSource=$null
try {
  $features=@(Get-WindowsOptionalFeature -Online | Where-Object {$_.FeatureName -in $featureNames} |
    ForEach-Object {[pscustomobject]@{name=$_.FeatureName;state=[string]$_.State}})
  $featureSource='dism'
} catch {
  # Ordinary desktop sessions can read the basic installed states through CIM.
  try {
    $filter=($featureNames | ForEach-Object {"Name='$_'"}) -join ' OR '
    $states=@{1='Enabled';2='Disabled';3='Absent';4='Unknown'}
    $features=@(Get-CimInstance -ClassName Win32_OptionalFeature -Filter $filter -Property Name,InstallState |
      ForEach-Object {
        $state=$states[[int]$_.InstallState]
        if (!$state) {$state='Unknown'}
        [pscustomobject]@{name=$_.Name;state=$state}
      })
    $featureSource='cim'
  } catch {}
}
if ($features.Count -lt $featureNames.Count) {$unreadable+='windowsFeatures'}
$backend=$null
try {
  foreach ($file in 'settings-store.json','settings.json') {
    $settings=Join-Path $env:APPDATA "Docker\$file"
    if (Test-Path -LiteralPath $settings -PathType Leaf) {
      $docker=Get-Content -LiteralPath $settings -Raw -Encoding UTF8 | ConvertFrom-Json
      $engine=([string]$docker.EngineTypeWindows).Trim().ToLowerInvariant().Replace('-','')
      $engines=@{dockervmm='docker-vmm';wsl2='wsl-2';hyperv='hyper-v';windows='windows'}
      if ($engine) {$backend=$engines[$engine]}
      elseif ($docker.WslEngineEnabled -is [bool] -and $docker.WslEngineEnabled) {$backend='wsl-2'}
      break
    }
  }
} catch {$unreadable+='dockerSettings'}

# Keep registry display names, VM names and the Docker settings document local.
$families=@(
  @('VMware Workstation/Player','^VMware (Workstation|Player)\b','^(vmx86|VMwareHostd|VMAuthdService)$','^vmware-vmx($|-)'),
  @('VirtualBox','^(Oracle (VM )?)?VirtualBox(\s+\d|$)','^VBox(Sup|Drv|NetLwf|NetAdp6|USBMon)$','^(VirtualBoxVM|VBoxHeadless|VBoxSDL)$'),
  @('Hyper-V','^$','^vmms$','^vmwp$'),
  @('WSL','^Windows Subsystem for Linux\b','^(WslService|LxssManager)$','^vmmemWSL$'),
  @('QEMU','^QEMU($| for Windows|\s+\d)','^$','^qemu-system-'),
  @('Android Studio/Emulator','^(Android Emulator|Android Studio)\b','^(aehd|gvm|intelhaxm)$','^emulator$'),
  @('Genymotion','^Genymotion\b','^$','^genymotion$'),
  @('BlueStacks','^BlueStacks\b','^BstHd','^HD-Player$'),
  @('Docker Desktop','^Docker Desktop\b','^com\.docker\.service$','^com\.docker\.backend$'),
  @('Podman','^Podman\b','^$','^(podman|podman desktop)$'),
  @('Rancher Desktop','^Rancher Desktop\b','^$','^Rancher Desktop$')
)
$signals=@(foreach ($family in $families) {
  $apps=@($packages | Where-Object {$_.DisplayName -match $family[1]})
  $service=[bool]($services -match $family[2])
  $active=@($workers -match $family[3]).Count
  if ($apps.Count -or $service -or $active) {
    $versions=@($apps | ForEach-Object {[string]$_.DisplayVersion} |
      Where-Object {$_ -match '^\d+(\.\d+){0,5}$' -and $_.Length -le 40} | Sort-Object -Unique | Select-Object -First 5)
    [pscustomobject]@{product=$family[0];package=[bool]$apps.Count;versions=$versions;serviceOrDriver=$service;processCount=$active}
  }
})
[pscustomobject]@{signals=$signals;features=$features;featureSource=$featureSource;dockerBackend=$backend;unreadable=@($unreadable | Sort-Object -Unique)} |
  ConvertTo-Json -Compress -Depth 4
`;

const inventory=z.object({
  signals:z.array(z.object({
    product:z.enum(["VMware Workstation/Player","VirtualBox","Hyper-V","WSL","QEMU","Android Studio/Emulator","Genymotion","BlueStacks","Docker Desktop","Podman","Rancher Desktop"]),
    package:z.boolean(),versions:z.array(z.string().max(40).regex(/^\d+(?:\.\d+){0,5}$/)).max(5),
    serviceOrDriver:z.boolean(),processCount:z.number().int().nonnegative(),
  })).max(11),
  features:z.array(z.object({
    name:z.enum(["HypervisorPlatform","VirtualMachinePlatform","Microsoft-Hyper-V-All","Microsoft-Windows-Subsystem-Linux"]),
    state:z.enum(["Enabled","Disabled","EnablePending","DisablePending","PartiallyInstalled","DisabledWithPayloadRemoved","Superseded","Absent","Unknown"]).catch("Unknown"),
  })).max(4),
  featureSource:z.enum(["dism","cim"]).nullable(),
  dockerBackend:z.enum(["docker-vmm","wsl-2","hyper-v","windows"]).nullable(),
  unreadable:z.array(z.enum(["packages","services","processes","windowsFeatures","dockerSettings"])).max(5),
});

export async function windowsDiagnosticContext(timeLeftMs=8_000,signal?:AbortSignal) {
  const unavailable="Automatic inventory unavailable. Gather the read-only evidence interactively.";
  let evidence=unavailable;
  if (process.env.SystemRoot && timeLeftMs>0 && !signal?.aborted) {
    try {
      const shell=join(process.env.SystemRoot,"System32","WindowsPowerShell","v1.0","powershell.exe");
      const {stdout}=await execute(shell,["-NoLogo","-NoProfile","-NonInteractive","-Command",scan],
        {windowsHide:true,encoding:"utf8",timeout:Math.min(timeLeftMs,8_000),maxBuffer:32*1024,signal});
      evidence=JSON.stringify(inventory.parse(JSON.parse(stdout.trim())));
    } catch { /* Missing PowerShell, denied access or a slow host must still allow the diagnostic chat to open. */ }
  }
  return `Windows host setup for this XCRM diagnostic chat and its subsequent turns.
Initial read-only observations of installed software, services/drivers, matching processes, Windows features and the Docker backend
${evidence}

1. Complete the read-only inventory. Establish Windows edition/build, architecture, elevation, pending reboot,
and whether this is a physical host or a guest that needs nested virtualization. Identify the selected Docker backend.
Read optional feature states including pending changes, hypervisor startup configuration and VBS, Memory Integrity
and Credential Guard status. CIM reports basic installed states. Verify pending changes separately and treat missing
features or an unknown backend as information gaps. For Docker VMM check HypervisorPlatform and VirtualMachinePlatform. For WSL 2 use
wsl --status, wsl --version and wsl --list --verbose. Check the actual backend's requirements for this OS.

2. Identify installed versions and workloads, including portable installations and emulators. Use Get-VM for Hyper-V.
For VirtualBox list registered and running VMs and read VMState with VBoxManage showvminfo when needed.
For VMware use vmrun -T ws list for running guests and consult the local library for powered-off or suspended guests.
Treat zero workers, unreadable sources and other user accounts as gaps where applicable. Ask about critical or nested
workloads when the inventory is incomplete. Keep VM names, paths and raw inventories on the host.

3. If the stand already works, verify it without changing Windows. Otherwise compare vendor guidance for the installed
versions with the proposed change, including effects on execution backends, performance and nested virtualization.
If there is a known conflict, preserve the current setup and offer a compatible option. If the impact is unknown,
resolve it with the owner before changing anything. Preserve VM power states, disks, snapshots, networks and security settings.

4. Before changing Windows features, WSL, boot settings or a virtualization backend, show the current and proposed
states, exact commands and dependencies, affected workloads, reboot requirements and a rollback plan. Include any
indirect changes by installers. Ask the user to approve this specific plan in this chat and end the turn.
Proceed only after a new affirmative reply. Launching the chat, Full Access, UAC, silence or general setup permission
does not authorize these changes. On refusal, leave the Windows configuration as found.

5. After approval, recheck the baseline. Get fresh approval if the plan, machine state or impact changed. Apply the
approved missing Windows features yourself using elevated Enable-WindowsOptionalFeature with -NoRestart, or the DISM
equivalent. Record actual changes and pending states. Ask separately before rebooting, shutting down a guest or
rolling back. After changes and any approved reboot, compare the affected workloads with the baseline without changing
their power states. Verify the default Docker context, Compose and an isolated Python container. Report the results.`;
}
