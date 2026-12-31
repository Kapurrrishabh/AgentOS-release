#!/bin/bash
# Removes AgentOS. Your data stays, unless you ask for that and type it out.
#
#   scripts/uninstall.sh --plan     only show what it would remove
#   scripts/uninstall.sh            remove the program
#   scripts/uninstall.sh --data     also delete all data of AgentOS
set -euo pipefail

base="$HOME/.agentos"
system=$(uname -s)
data="$HOME/Library/Application Support/AgentOS"
[ "$system" != Linux ] || data="$HOME/.local/share/AgentOS"
data=${AGENTOS_HOME:-$data}
# Without "..", links and a slash at the end. They would hide that it is your home folder.
[ ! -d "$data" ] || data=$(cd "$data" && pwd -P)
plan="" with_data=""

say() { printf '%s\n' "$*"; }
fail() {
  printf '%s\n' "$1" >&2
  exit "${2:-1}"
}

for word in "$@"; do
  case $word in
    --plan) plan=1 ;;
    --data) with_data=1 ;;
    -h | --help)
      sed -n '2,6s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *) fail "Unknown option $word. There are --plan and --data." 2 ;;
  esac
done

# Links that lead to a version in our folder. Everything else named agentos is left alone.
links() {
  local IFS=: folder
  set -f
  {
    sed -n 's/^link=//p' "$base/installed" 2>/dev/null || true
    for folder in $PATH; do printf '%s\n' "${folder%/}/agentos"; done
  } | awk '!seen[$0]++' | while IFS= read -r link; do
    [ -L "$link" ] && [[ $(readlink "$link") == "$base"/venv-* ]] && printf '%s\n' "$link"
  done || true
}

# With "package", which get.sh keeps. This script may lie in it: Bash has it open until the end.
versions() {
  find "$base" -maxdepth 1 -type d \( -name 'venv-*' -o -name package -o -name package.old \) 2>/dev/null | sort || true
}

is_ours() {
  # Whatever AGENTOS_HOME says: only a folder that looks like the data of AgentOS.
  [[ $1 == /*/* && $(cd "$HOME" && pwd -P)/ != "$1"/* ]] && [ -f "$1/agentos.db" ]
}

# Linux tells it without a program such as pgrep or lsof, which a small one does not have. Without
# them, "nobody told me" would look like "nobody uses it".
is_running() {
  local one word
  if [ "$system" != Linux ]; then
    pgrep -u "$(id -u)" -f "$base/venv-[^ ]*/bin/" >/dev/null
    return
  fi
  for one in /proc/[0-9]*/cmdline; do
    while IFS= read -r -d '' word; do
      [[ $word != "$base"/venv-*/bin/* ]] || return 0
    done 2>/dev/null <"$one" || true # It can end while it is looked at.
  done
  return 1
}

data_is_used() {
  local one file
  if [ "$system" != Linux ]; then
    [ -n "$(lsof -t "$data/agentos.db" "$data/.agentos.db.agentos.lock" 2>/dev/null || true)" ]
    return
  fi
  for one in /proc/[0-9]*/fd/*; do
    for file in "$data/agentos.db" "$data/.agentos.db.agentos.lock"; do
      [ ! "$one" -ef "$file" ] || return 0
    done
  done
  return 1
}

found_links=$(links)
found_versions=$(versions)
if [ -z "$found_links$found_versions" ]; then
  say "AgentOS is not installed in $base."
else
  say "Remove the program:"
  [ -z "$found_links" ] || printf '%s\n' "$found_links" | sed 's/^/  link    /'
  [ -z "$found_versions" ] || printf '%s\n' "$found_versions" | sed 's/^/  folder  /'
fi
if [ -n "$with_data" ]; then
  if [ -d "$data" ]; then
    is_ours "$data" || fail "$data does not look like the data of AgentOS, so it is not touched." 2
    say "Delete all data: tasks, project memory, backups, and changes that are not merged:"
    say "  folder  $data ($(du -sh "$data" 2>/dev/null | cut -f 1 | tr -d ' '))"
    # A folder that you chose yourself can hold more than AgentOS put there.
    [ -z "${AGENTOS_HOME:-}" ] || say "  with all that is in it: $(ls -A "$data" | tr '\n' ' ')"
  else
    say "There is no data in $data."
    with_data=""
  fi
else
  say "Your data stays in $data"
fi
keys="in your Keychain"
[ "$system" != Linux ] || keys="in the key store of this Linux"
if [ -n "${WSL_DISTRO_NAME:-}" ]; then
  # They lie in one file with the data, which only Windows can open for you.
  if [ -n "$with_data" ]; then say "Your keys go with the data."; else say "Your keys stay there, too."; fi
  say "Not touched: branches named"
else
  say "Not touched: keys $keys (first: agentos disconnect <provider>), branches named"
fi
say "agentos/... in your projects, and other installations such as ~/.agentos-venv."
[ -z "${WSL_DISTRO_NAME:-}" ] ||
  say "Not touched either: the command agentos on Windows. The guide says how to remove it there."
[ -z "$plan" ] || exit 0

if [ -n "$found_versions" ] && is_running; then
  fail "AgentOS is still running. Close all its windows and try again."
fi
if [ -n "$with_data" ]; then
  # Also a window of an installation that is not ours. It would go on writing.
  ! data_is_used || fail "The data is in use. Close all windows of AgentOS and try again."
  # Asked before anything is removed, so that a no changes nothing at all.
  [ -t 0 ] || fail "Only a person at a terminal can delete the data. Nothing was removed." 2
  say "This cannot be undone. To delete the data, type: delete my data"
  read -r answer
  [ "$answer" = "delete my data" ] || fail "Nothing was removed." 2
fi

printf '%s\n' "$found_links" | while IFS= read -r link; do
  [ -z "$link" ] || rm "$link"
done
printf '%s\n' "$found_versions" | while IFS= read -r folder; do
  [ -z "$folder" ] || rm -rf "$folder"
done
rm -f "$base/installed"
rmdir "$base" 2>/dev/null || true
if [ -n "$with_data" ]; then
  rm -rf "$data"
  say "The program and all data are removed."
else
  say "The program is removed."
fi
