# Installs AgentOS on Windows 10 (22H2) and Windows 11, for you alone. It runs in WSL 2, the Linux
# that Windows has inside. For PowerShell, both the one of Windows (5.1) and the newer one (7):
#
#   irm <address of this file> | iex                             install, or upgrade
#   $env:AGENTOS_PLAN = 1; irm <address of this file> | iex      only show what it would do
#   $env:AGENTOS_UNINSTALL = 1; irm <address> | iex              remove the command from Windows
#   $env:AGENTOS_DISTRO = 'NAME'; irm <address> | iex            use this Linux of WSL
#
# As a saved file:  powershell -ExecutionPolicy Bypass -File install.ps1 -Plan
#
# This file belongs to exactly one version: it runs no other get.sh than the one with the checksum
# below. It has only letters of ASCII, because PowerShell 5.1 guesses the encoding of a download.
param(
    [switch] $Plan,
    [switch] $Uninstall,
    [string] $Distro = ''
)

# All of it is one block. So a part of this file runs nothing, and nothing of it stays in your
# window. A plain "exit" would close that window, so there is none.
& {
    param([bool] $Plan, [bool] $Uninstall, [string] $Distro, [bool] $IsFile)

    # scripts/pack_for_testers.py fills these in, when it packs a version.
    $version = '@VERSION@'
    $address = '@ADDRESS@'
    $checksum = '@CHECKSUM@'

    Set-StrictMode -Off
    $ErrorActionPreference = 'Stop'
    if ([Environment]::OSVersion.Platform -ne 'Win32NT') {
        Write-Host 'This is for Windows. On macOS and Linux, use the line with curl and get.sh.'
        $global:LASTEXITCODE = 1
        return
    }
    if ($env:AGENTOS_PLAN -and $env:AGENTOS_PLAN -ne '0') { $Plan = $true }
    if ($env:AGENTOS_UNINSTALL -and $env:AGENTOS_UNINSTALL -ne '0') { $Uninstall = $true }
    if (-not $Distro) { $Distro = [string] $env:AGENTOS_DISTRO }

    $again = 'irm ' + ($address -replace 'get\.sh$', 'install.ps1') + ' | iex'
    $packages = 'python3-venv bubblewrap git curl unzip'
    $folder = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AgentOS\bin'
    $command = Join-Path $folder 'agentos.cmd'
    $mark = 'rem Made by install.ps1 of AgentOS.'
    # A PowerShell with 32 bits sees another System32, without wsl.exe.
    $wsl = Join-Path $env:SystemRoot 'Sysnative\wsl.exe'
    if (-not (Test-Path -LiteralPath $wsl)) { $wsl = Join-Path $env:SystemRoot 'System32\wsl.exe' }

    # -- what runs in Linux -------------------------------------------------------------------

    # What is there. The mark at the beginning tells its lines from what a login may print.
    $look = @'
cd
echo "agentos:uid=$(id -u)"
version='import sys; print("%d.%d" % sys.version_info[:2])'
echo "agentos:python=$(python3 -I -c "$version" 2>/dev/null)"
fits='import ensurepip, sys, venv; sys.exit(sys.version_info < (3, 12))'
for one in python3.13 python3.12 python3.14 python3 none; do
  "$one" -I -c "$fits" 2>/dev/null && break
done
[ "$one" != none ] || echo "agentos:lacks=python3-venv"
[ -n "$(type -P bwrap)" ] || echo "agentos:lacks=bubblewrap"
for one in git curl unzip; do [ -n "$(type -P "$one")" ] || echo "agentos:lacks=$one"; done
[ -z "$(type -P apt-get)" ] || echo "agentos:apt=yes"
"$(wslpath -u "$1" 2>/dev/null)" /c "exit 7" </dev/null >/dev/null 2>&1
[ $? != 7 ] || echo "agentos:windows=yes"
true
'@

    # The download stays in Linux, so nothing can change its line ends or letters on the way.
    $get = @'
set -eu
cd
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
  --retry 3 --max-time 120 --output "$work/get.sh" "$1" || {
  echo "The download did not work, and nothing was changed. Is Linux connected to the internet?" >&2
  exit 1
}
if [ "$(sha256sum <"$work/get.sh" | cut -d ' ' -f 1)" != "$2" ]; then
  echo "The download is not the one that belongs to this file. Nothing was changed." >&2
  exit 1
fi
shift 2
/bin/bash "$work/get.sh" "$@"
'@

    $find = @'
link=$(sed -n 's/^link=//p' ~/.agentos/installed | head -1)
[ ! -x "$link" ] || echo "agentos:link=$link"
'@

    # The command for Windows. Its last line has to be the last one: so its exit code is the one of
    # AgentOS, also after && and ||. Between \" and \" stand only names, because for cmd.exe these
    # parts are outside of the quotes.
    $starter = @'
@echo off
{mark}
rem It starts AgentOS in {distro}, in the folder where you are.
setlocal EnableExtensions DisableDelayedExpansion
if /i "%CD%"=="%SystemRoot%" goto windows
if /i "%CD%"=="%SystemRoot%\System32" goto windows
set "AGENTOS_FOLDER=%CD%"
set "WSLENV=AGENTOS_FOLDER:%WSLENV%"
set "AGENTOS_WSL=%SystemRoot%\System32\wsl.exe"
if exist "%SystemRoot%\Sysnative\wsl.exe" set "AGENTOS_WSL=%SystemRoot%\Sysnative\wsl.exe"
goto start
:windows
echo AgentOS works in the folder of a project, and this is a folder of Windows itself.
echo Go to your project first, for example: cd %USERPROFILE%\my-project
echo If you came from a folder in the network or in Linux, such as \\wsl.localhost: Windows starts
echo no command like this one there. For a folder in Linux, open {distro} and type agentos there.
exit /b 1
:start
"%AGENTOS_WSL%" -d {distro} --exec /bin/bash -lc "folder=$(wslpath -u \"$AGENTOS_FOLDER\" 2>/dev/null) && cd \"$folder\" || { echo 'Linux cannot reach this folder. Use one on a drive of this computer, such as C:' >&2; exit 1; }; unset AGENTOS_FOLDER; exec \"$0\" \"$@\"" {link} %*
'@

    # -- helpers ------------------------------------------------------------------------------

    function Say([string] $text) { Write-Host $text }

    # As the programs of Windows read it: a quote gets a backslash, and those before it are doubled.
    function Quote([string] $word) {
        '"' + (($word -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
    }

    # A login shell, so that the PATH is nearly the one that you have in Linux. What a tool such as
    # nvm puts at the end of .bashrc is missing.
    function Start-Linux([string] $name, [string] $script, [string[]] $words, [bool] $listen) {
        $line = @('-lc', $script.Replace("`r", ''), 'agentos') + @($words | Where-Object { $_ })
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = $wsl
        $quoted = ($line | ForEach-Object { Quote $_ }) -join ' '
        $start.Arguments = "-d $name --exec /bin/bash $quoted"
        # The folder where you are may be one that Linux cannot reach.
        $start.WorkingDirectory = $env:SystemRoot
        $start.UseShellExecute = $false
        if ($listen) {
            $start.CreateNoWindow = $true
            $start.RedirectStandardInput = $true
            $start.RedirectStandardOutput = $true
            $start.RedirectStandardError = $true
            $start.StandardOutputEncoding = [System.Text.Encoding]::UTF8
            $start.StandardErrorEncoding = [System.Text.Encoding]::UTF8
            # Its own messages are in UTF-16 otherwise. An older WSL does not know this, see below.
            $start.EnvironmentVariables['WSL_UTF8'] = '1'
        }
        [System.Diagnostics.Process]::Start($start)
    }

    # Runs it in this window, where you can read and answer. Gives the exit code.
    function Invoke-Linux([string] $name, [string] $script, [string[]] $words) {
        $process = Start-Linux $name $script $words $false
        $process.WaitForExit()
        $process.ExitCode
    }

    # Runs it unseen. Gives what it said behind the mark, as a table of lists.
    function Read-Linux([string] $name, [string] $script, [string[]] $words) {
        $process = Start-Linux $name $script $words $true
        $process.StandardInput.Close()
        $errors = $process.StandardError.ReadToEndAsync()
        # In UTF-16 every second letter is a zero.
        $said = $process.StandardOutput.ReadToEnd().Replace("`0", '')
        $process.WaitForExit()
        $about = @{ uid = @(); python = @(); lacks = @(); apt = @(); windows = @(); link = @() }
        foreach ($row in $said -split "`n") {
            if ($row -match '^agentos:(\w+)=(.*?)\s*$') { $about[$Matches[1]] += $Matches[2] }
        }
        if ($process.ExitCode -ne 0) {
            $why = ($said + "`n" + $errors.Result.Replace("`0", '')).Trim()
            throw "$name does not work. WSL says:`n$why"
        }
        $about
    }

    # What WSL has. This is where the Windows Terminal looks, too. Asking wsl.exe would offer to
    # install it if it is missing. "Version" is not the one of WSL there: the flag 8 stands for 2.
    function Get-Linux {
        $root = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
        if (-not (Test-Path -LiteralPath $wsl) -or -not (Test-Path -LiteralPath $root)) { return }
        foreach ($key in Get-ChildItem -LiteralPath $root) {
            $name = [string] $key.GetValue('DistributionName')
            if ($name -match '^[A-Za-z0-9._-]+$') {
                New-Object PSObject -Property @{
                    Name = $name; IsTwo = (([int] $key.GetValue('Flags', 0)) -band 8) -ne 0
                }
            }
        }
    }

    function Select-Linux {
        $all = @(Get-Linux)
        $wanted = @('Ubuntu-24.04', 'Ubuntu-26.04', 'Ubuntu')
        if ($Distro) { $wanted = @($Distro) }
        $fitting = @(foreach ($name in $wanted) { $all | Where-Object { $_.Name -eq $name } })
        $two = @($fitting | Where-Object { $_.IsTwo })
        if ($two.Count) { return $two[0].Name }
        if ($fitting.Count) {
            $name = $fitting[0].Name
            throw @"
$name uses WSL 1, and AgentOS needs WSL 2. Nothing was changed. Back up what is important to you
in $name, then convert it with this line, and run this again:
  wsl --set-version $name 2
"@
        }
        if ($Distro) {
            $names = 'none'
            if ($all.Count) { $names = ($all | ForEach-Object { $_.Name }) -join ', ' }
            throw "WSL has no Linux named $Distro. There is: $names. Nothing was changed."
        }
        throw @"
Ubuntu 24.04 is not here yet, and nothing was changed. This is how to get it. If WSL is missing as
well, Windows needs an administrator for this, and perhaps a restart:
1. Right-click the Start button, choose "Terminal (Admin)" or "PowerShell (Admin)", and type:
     wsl --install -d Ubuntu-24.04
   If Windows does not know this name, type "wsl --update" first. If you had to sign in with
   another account for this, type "wsl --install --no-distribution" there, and the line above in
   a normal window of your own: each account has its own Ubuntu.
2. Restart Windows if it asks for that.
3. Ubuntu asks for a name and a password. They are for Linux alone. Then close its window.
4. In a normal window of PowerShell, use this line again:
     $again
"@
    }

    # Whether a file with our name is ours. A file of somebody else is never replaced or removed.
    function Test-Ours {
        @(Get-Content -LiteralPath $command -TotalCount 2) -contains $mark
    }

    # Your own PATH, never the one of the computer. Other parts of it stay exactly as they are: the
    # usual way of .NET would turn a part such as %USERPROFILE%\bin into fixed text.
    function Set-OnPath([bool] $wanted) {
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
        try {
            $old = [string] $key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
            $kind = 'ExpandString'
            if ($key.GetValueNames() -contains 'Path') { $kind = $key.GetValueKind('Path') }
            $parts = @($old -split ';')
            if (($parts -contains $folder) -eq $wanted) { return }
            if (-not $wanted) {
                $new = @($parts | Where-Object { $_ -ne $folder }) -join ';'
            } elseif (-not $old) {
                $new = $folder
            } elseif ($old.EndsWith(';')) {
                $new = $old + $folder + ';'
            } else {
                $new = $old + ';' + $folder
            }
            $key.SetValue('Path', $new, $kind)
        } finally {
            $key.Close()
        }
        # .NET tells all programs whenever it changes a variable. So new windows know the PATH.
        $nothing = 'AGENTOS_' + [guid]::NewGuid().ToString('N')
        [Environment]::SetEnvironmentVariable($nothing, 'x', 'User')
        [Environment]::SetEnvironmentVariable($nothing, [NullString]::Value, 'User')
    }

    # Whether the new command starts AgentOS. It is started as cmd.exe does it when you type it.
    function Test-Command {
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
        $start.Arguments = '/d /c .\agentos.cmd --version'
        $start.WorkingDirectory = $folder
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $process = [System.Diagnostics.Process]::Start($start)
        $said = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
        $process.ExitCode -eq 0 -and $said.Trim()
    }

    # -- installing ---------------------------------------------------------------------------

    function Install-Packages([string] $name, $about) {
        $line = "sudo apt-get update && sudo apt-get install -y $packages"
        Say ''
        Say "$name lacks packages that AgentOS needs: $($about.lacks -join ', ')"
        if (-not $about.apt) {
            throw "Install them with the package manager of $name, then run this again."
        }
        if ($Plan) {
            Say "This line would install them in $name, after you have said yes:"
            Say "  $line"
            return
        }
        Say "This line installs them in $name. Linux asks for the password that you chose there,"
        Say 'and this script does not see it:'
        Say "  $line"
        $answer = ''
        if (-not [Console]::IsInputRedirected -and $Host.Name -notlike '*ISE*') {
            $answer = Read-Host 'Run it now? Type yes'
        }
        if ($answer -ne 'yes') {
            throw "Nothing was changed. Type that line in $name yourself, then run this again."
        }
        if ((Invoke-Linux $name $line @()) -ne 0) {
            throw 'The packages could not be installed. The reason stands above.'
        }
    }

    function Install-AgentOS {
        Say "AgentOS $version for Windows. It runs in WSL 2, the Linux that Windows has inside."
        Say '1. Look for Ubuntu in WSL 2. If it is missing, you are told what to type.'
        Say "2. Install the packages in Ubuntu that are missing, once you have said yes: $packages"
        Say '3. Install AgentOS in Ubuntu, for your user there.'
        Say "4. Make the command agentos for Windows in $folder"
        Say '   and put this folder on your own PATH.'
        Say 'It changes nothing for other users of this computer.'
        if ($checksum -notmatch '^[0-9a-f]{64}$') {
            throw 'This file belongs to no version yet. Take the one from the page of a release.'
        }
        if ([Environment]::OSVersion.Version.Build -lt 19041) {
            throw 'This Windows is too old for WSL 2. AgentOS needs Windows 10 (22H2) or 11.'
        }
        if ((Test-Path -LiteralPath $command) -and -not (Test-Ours)) {
            throw "$command is not from this installer, so it is left alone. Move it away first."
        }

        $name = Select-Linux
        Say ''
        Say "Looking into $name ..."
        $cmd = Join-Path $env:SystemRoot 'System32\cmd.exe'
        $about = Read-Linux $name $look @($cmd)
        if (-not $about.uid) { throw "$name does not answer. Open it once, then run this again." }
        if ($about.uid -contains '0') {
            throw @"
$name has no user for you yet, only root. Nothing was changed. Type this, choose a name and a
password if it asks for them, then type "exit" and run this again:
  wsl -d $name
If it does not ask, make a user there (any short name for NAME):
  adduser NAME && usermod -aG sudo NAME
and let WSL begin with this user:
  wsl --manage $name --set-default-user NAME
"@
        }
        if (-not $about.windows) {
            throw @"
$name cannot start programs of Windows, and AgentOS lets Windows protect your keys. Nothing was
changed. In $name, open the file /etc/wsl.conf with "sudo nano /etc/wsl.conf". Under [interop] it
must not say enabled=false. Then type this in PowerShell, and run this again:
  wsl --terminate $name
"@
        }
        if ($about.lacks -contains 'python3-venv' -and $about.python[0] -match '^3\.(\d|1[01])$') {
            throw @"
$name has Python $($about.python[0]), and AgentOS needs 3.12 or later. Nothing was changed.
Install Ubuntu 24.04 beside it, then run this again:
  wsl --install -d Ubuntu-24.04
"@
        }
        if ($about.lacks) {
            Install-Packages $name $about
            if (-not $Plan) {
                $about = Read-Linux $name $look @($cmd)
                if ($about.lacks) { throw "Still missing in ${name}: $($about.lacks -join ', ')" }
            }
        }

        if ($Plan) {
            if (-not $about.lacks) {
                Say ''
                Say "The installer for Linux says this about ${name}:"
                if ((Invoke-Linux $name $get @($address, $checksum, '--plan')) -ne 0) {
                    throw 'The reason stands above. Nothing was changed.'
                }
            }
            Say ''
            Say 'That was only the plan. Nothing was changed. To install:'
            Say "  `$env:AGENTOS_PLAN = ''; $again"
            return
        }

        Say ''
        if ((Invoke-Linux $name $get @($address, $checksum)) -ne 0) {
            throw "AgentOS was not installed in $name. The reason stands above."
        }
        $link = [string] (Read-Linux $name $find @()).link
        if ($link -notmatch '^/[A-Za-z0-9._/@+-]+$') {
            throw "AgentOS is in $name, but its command was not found there. Type agentos in $name."
        }

        $text = $starter.Replace("`r", '').Replace('{mark}', $mark)
        $text = $text.Replace('{distro}', $name).Replace('{link}', $link).Replace("`n", "`r`n")
        [void] (New-Item -ItemType Directory -Force -Path $folder)
        [System.IO.File]::WriteAllText($command, $text + "`r`n", [System.Text.Encoding]::ASCII)
        if (-not (Test-Command)) {
            throw @"
AgentOS is installed in $name, but the command of Windows does not start it yet. In $name you can
use it: type agentos there. To try again, use this line once more:
  $again
"@
        }
        Set-OnPath $true
        if (($env:Path -split ';') -notcontains $folder) {
            $env:Path = $env:Path.TrimEnd(';') + ';' + $folder
        }

        Say ''
        Say "AgentOS $version is installed. In PowerShell or the command prompt, go to the folder"
        Say 'of a project and type: agentos'
        Say "The lines above that begin with bash are for Linux. Open it with: wsl -d $name"
        Say "Remove the command from Windows: `$env:AGENTOS_UNINSTALL = 1; $again"
        $first = Get-Command agentos -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($first -and $first.Path -ne $command) {
            Say "Another agentos comes first on your PATH: $($first.Path)"
        }
    }

    # -- removing -----------------------------------------------------------------------------

    function Uninstall-Command {
        $name = 'Ubuntu'
        if (Test-Path -LiteralPath $command) {
            if (-not (Test-Ours)) {
                throw "$command is not from this installer, so it is left alone."
            }
            $text = Get-Content -LiteralPath $command -Raw
            if ($text -match ' -d (\S+) --exec ') { $name = $Matches[1] }
            Say "Remove the command $command"
        } else {
            Say "There is no $command"
        }
        Say 'Remove its folder from your PATH.'
        if (-not $Plan) {
            if (Test-Path -LiteralPath $command) { Remove-Item -LiteralPath $command }
            Set-OnPath $false
            foreach ($one in @($folder, (Split-Path -Parent $folder))) {
                if (-not (Test-Path -LiteralPath $one)) { continue }
                if (-not (Get-ChildItem -LiteralPath $one -Force)) { Remove-Item -LiteralPath $one }
            }
            $env:Path = @($env:Path -split ';' | Where-Object { $_ -ne $folder }) -join ';'
            Say 'Done.'
        }
        Say "AgentOS itself and your data are in Linux, and stay. To remove AgentOS there, open"
        Say "$name and type (--plan only shows it, --data also deletes your data):"
        Say '  bash ~/.agentos/package/scripts/uninstall.sh --plan'
        Say 'WSL and Ubuntu stay as they are.'
        if ($env:AGENTOS_UNINSTALL) {
            Say "To install it again from this window, first type: `$env:AGENTOS_UNINSTALL = ''"
        }
    }

    try {
        if ($Uninstall) { Uninstall-Command } else { Install-AgentOS }
        $global:LASTEXITCODE = 0
    } catch {
        Write-Host ''
        Write-Host $_.Exception.Message -ForegroundColor Yellow
        $global:LASTEXITCODE = 1
        # Whoever starts the file from another program sees that it did not work.
        if ($IsFile) { throw 'AgentOS: not done. The reason stands above.' }
    }
} ([bool] $Plan) ([bool] $Uninstall) $Distro ($PSCommandPath -like '*install*.ps1')
