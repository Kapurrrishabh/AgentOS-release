#!/bin/bash
# Downloads AgentOS and installs it for you alone. It never needs an administrator.
#
#   curl -fsSL <address of this file> | bash                  install, or upgrade
#   curl -fsSL <address of this file> | bash -s -- --plan     only show what it would do
#
# All options of scripts/install.sh work here, too. This file belongs to exactly one version: it
# takes no other package than the one with the checksum below.
set -euo pipefail

# scripts/pack_for_testers.py fills these in, when it packs a version.
version="@VERSION@"
address="@ADDRESS@"
checksum="@CHECKSUM@"

say() { printf '%s\n' "$*"; }
fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

# -- the same lines stand in get.sh and in install.sh: begin ---------------------------------

as_root() {
  say "Run this without sudo. AgentOS is installed for you alone."
  if [ "$(uname -s)" != Linux ] || [ -n "${SUDO_USER:-}" ]; then return; fi
  say "If this Linux has no user but root, make one for yourself (any short name for NAME):"
  say "  adduser NAME && usermod -aG sudo NAME"
  if [ -n "${WSL_DISTRO_NAME:-}" ]; then
    say "Let WSL begin with this user. In PowerShell on Windows, type"
    say "  wsl --manage $WSL_DISTRO_NAME --set-default-user NAME"
    say "Then open a new window of $WSL_DISTRO_NAME, and run this again."
  else
    say "Then log in as this user, and run this again."
  fi
}

# In one word: good, old, venv (only that part is missing), or broken.
about_python() {
  "$1" -I -c '
import sys
if sys.version_info < (3, 12):
    print("old")
elif sys.maxsize < 2**32:
    print("broken")
else:
    try:
        import ensurepip, venv
    except ImportError:
        print("venv")
    else:
        print("good")' 2>/dev/null || echo broken
}

# Says what this Linux lacks and how to get it, or nothing if all is there. $1 is not empty if the
# person named a Python. After it come the programs that are needed besides bubblewrap.
missing_on_linux() {
  local named=$1 name found="" state="" without_venv="" packages="" said
  shift
  case $(uname -m) in
    x86_64 | aarch64) ;;
    *)
      say "AgentOS needs a processor of the kind x86_64 or aarch64. This one is $(uname -m)."
      return
      ;;
  esac
  case $(uname -r) in
    *-Microsoft) # WSL 2 says "microsoft-standard-WSL2".
      say "This is WSL 1, and AgentOS needs WSL 2. In PowerShell on Windows, type"
      say "  wsl --set-version ${WSL_DISTRO_NAME:-NAME} 2"
      return
      ;;
  esac
  if ! getconf GNU_LIBC_VERSION >/dev/null 2>&1; then
    say "AgentOS needs a Linux with glibc, such as Ubuntu or Debian. Alpine does not work."
    return
  fi

  if [ -z "$named" ]; then
    # The last one is the Python of this Linux itself.
    for name in python3.13 python3.12 python3.14 python3; do
      found=$(type -P "$name" || true)
      [ -n "$found" ] || continue
      state=$(about_python "$found")
      [ "$state" != good ] || break
      [ "$state" != venv ] || without_venv=$name
    done
    if [ "$state" = good ]; then
      :
    elif [ -n "$without_venv" ]; then
      packages=" $without_venv-venv"
    elif [ "$state" = old ]; then
      say "This Linux has $("$found" -V 2>&1). AgentOS needs 3.12 or later, which Ubuntu 22.04 and"
      say "Debian 12 do not have. Use Ubuntu 24.04, Debian 13 or later. Or install a newer Python"
      say "beside the one that is there, and name it with --python FILE."
      return
    else
      packages=" python3-venv"
    fi
  fi
  for name in bwrap "$@"; do
    [ -n "$(type -P "$name" || true)" ] || packages="$packages ${name/bwrap/bubblewrap}"
  done
  if [ -n "$packages" ]; then
    say "AgentOS needs packages that this Linux does not have yet:$packages"
    if [ -n "$(type -P apt-get || true)" ]; then
      say "Install them with this line, then run this again:"
      say "  sudo apt-get update && sudo apt-get install -y$packages"
    else
      say "Install them with the package manager of this Linux, then run this again."
    fi
    return
  fi

  # It can be there without being allowed to work. AgentOS would then run no program of an agent.
  if ! said=$(bwrap --unshare-all --ro-bind / / --proc /proc --dev /dev true 2>&1); then
    say "bubblewrap is here, but this Linux does not let it work: $said"
    say "AgentOS closes off the programs of agents with it, and runs none without it."
    if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ]; then
      say "Ubuntu has a rule that allows it to bubblewrap. Switch it on, then run this again:"
      say "  sudo apt-get update && sudo apt-get install -y apparmor-profiles"
      say "  sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/"
      say "  sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict"
    else
      say "Inside a container, such as one of Docker, that is usual. Use a Linux outside of it."
    fi
  fi
}

# Every Mac has the first program, and every Linux the second.
sha256() {
  if [ -n "$(type -P shasum || true)" ]; then shasum -a 256; else sha256sum; fi | cut -d ' ' -f 1
}

# -- the same lines stand in get.sh and in install.sh: end -----------------------------------

# All of it is in one function, which the block at the end starts. So nothing runs if only a part of
# this file arrived.
main() {
  local word plan="" named="" base="$HOME/.agentos" package terminal=/dev/null said
  for word in "$@"; do
    case $word in
      -h | --help)
        say "Installs AgentOS $version for you alone. Without an option it installs or upgrades."
        say "  --plan             Only show what would be done. Nothing is changed."
        say "  --link-dir FOLDER  Put the command \"agentos\" into this folder."
        say "  --python FILE      Use this Python (3.12 or later)."
        say "  --basic            Leave out the packages for Codex, Groq and Gemini."
        return 0
        ;;
      --plan) plan=1 ;;
      --python) named=1 ;;
      --back | --wheel) fail "That needs no download: bash $base/package/scripts/install.sh $word" ;;
    esac
  done
  [[ $checksum =~ ^[0-9a-f]{64}$ ]] ||
    fail "This file belongs to no version yet. Take the one from the page of a release."

  # The wrong computer is said before anything is downloaded.
  [ "$(id -u)" != 0 ] || fail "$(as_root)"
  if [ "$(uname -s)" = Linux ]; then
    said=$(missing_on_linux "$named" git curl unzip)
    [ -z "$said" ] || fail "$said"
  elif [ "$(uname -s)" != Darwin ]; then
    fail "AgentOS runs on macOS, on Linux, and on Windows in WSL 2. This is $(uname -s)."
  # A terminal under Rosetta says x86_64, also on Apple silicon.
  elif [ "$(uname -m)" != arm64 ] &&
    [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" != 1 ]; then
    fail "AgentOS needs a Mac with Apple silicon (M1 or later). This one has an Intel processor."
  fi

  umask 077
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  trap 'exit 130' INT TERM HUP
  say "Downloading AgentOS $version ..."
  curl --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
    --retry 3 --max-time 600 --output "$work/agentos.zip" "$address" ||
    fail "The download did not work, and nothing was changed. Check your internet connection."
  [ "$(sha256 <"$work/agentos.zip")" = "$checksum" ] ||
    fail "The download is not the package that belongs to this file. Nothing was changed."
  mkdir "$work/package"
  unzip -q "$work/agentos.zip" -d "$work/unpacked"
  package="$work/unpacked/agentos-$version-beta"
  [ -f "$package/scripts/install.sh" ] || fail "The package is not complete. Nothing was changed."

  # The input of this script is the script itself. A person answers at the terminal, if there is one.
  if (: </dev/tty) 2>/dev/null; then terminal=/dev/tty; fi
  /bin/bash "$package/scripts/install.sh" "$@" <"$terminal"
  [ -z "$plan" ] || return 0

  # It is kept, so that you can go back or remove AgentOS without a download.
  rm -rf "$base/package.old"
  [ ! -e "$base/package" ] || mv "$base/package" "$base/package.old"
  mv "$package" "$base/package"
  rm -rf "$base/package.old"
  say ""
  say "The guide:                       $base/package/READ ME FIRST.md"
  say "Go back to the version before:   bash $base/package/scripts/install.sh --back"
  say "Remove AgentOS (your data stays): bash $base/package/scripts/uninstall.sh"
}

# Bash reads this block to its end before it runs anything of it.
{
  main "$@"
  exit
}
