#!/bin/bash
# Installs AgentOS for you alone, or brings it up to date. It never needs an administrator.
#
#   scripts/install.sh --plan     only show what it would do
#   scripts/install.sh            install, or upgrade with a backup of the database first
#   scripts/install.sh --back     go back to the version before
#
# Every version gets a folder of its own in ~/.agentos, so the one before stays usable. The link
# named "agentos" is changed last, when the new version has worked once.
set -euo pipefail
unset PYTHONPATH PYTHONHOME CDPATH
# SAFEPATH: the folder where you stand may be a project of somebody else. Python would otherwise
# run a file named venv.py or pip.py there.
export PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1 PIP_DISABLE_PIP_VERSION_CHECK=1

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
base="$HOME/.agentos"
state="$base/installed"
system=$(uname -s)
plan="" back="" yes="" wheel="" python="" link_folder="" lock_name="requirements-extras.lock"
work="" target="" locked="" finished="" in_use=""

say() { printf '%s\n' "$*"; }
fail() {
  printf '%s\n' "$*" >&2
  exit 1
}
wrong() {
  printf '%s\n' "$*" >&2
  exit 2
}

usage() {
  cat <<'END'
Usage: scripts/install.sh [options]

  --plan             Only show what would be done. Nothing is changed.
  --back             Go back to the version that was installed before.
  --wheel FILE       Install this package. Without it, one is packed from this folder.
  --python FILE      Use this Python (3.12 or later).
  --link-dir FOLDER  Put the command "agentos" into this folder.
  --basic            Leave out the packages for Codex, Groq and Gemini.
  --yes              With --back: also put the older database back without asking.
END
}

while [ $# -gt 0 ]; do
  case $1 in
    --plan) plan=1 ;;
    --back) back=1 ;;
    --yes) yes=1 ;;
    --basic) lock_name="requirements.lock" ;;
    --wheel | --python | --link-dir)
      [ $# -gt 1 ] || wrong "$1 needs a value. See --help."
      case $1 in
        --wheel) wheel=$2 ;;
        --python) python=$2 ;;
        --link-dir) link_folder=$2 ;;
      esac
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *) wrong "Unknown option $1. See --help." ;;
  esac
  shift
done

tidy_up() {
  local code=$?
  set +e # Whatever goes wrong here, the rest is still done.
  trap '' INT TERM HUP
  [ -z "$in_use" ] || put_database_back
  [ -z "$work" ] || rm -rf "$work"
  # A half-made folder is of no use. The next run starts it again.
  if [ -n "$target" ] && [ -z "$finished" ] && [ ! -f "$target/agentos-installed" ]; then
    rm -rf "$target"
  fi
  [ -z "$locked" ] || rmdir "$base/.installing" 2>/dev/null || true
  exit "$code"
}
trap tidy_up EXIT
trap 'exit 130' INT TERM HUP

# -- what is there ---------------------------------------------------------------------------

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

check_computer() {
  local said
  [ "$(id -u)" != 0 ] || wrong "$(as_root)"
  if [ "$system" = Linux ]; then
    # The way back needs nothing new, and has to stay open whatever has happened to this Linux.
    [ -z "$back" ] || return 0
    said=$(missing_on_linux "$python" git)
    [ -z "$said" ] || wrong "$said"
  elif [ "$system" != Darwin ]; then
    wrong "AgentOS runs on macOS, on Linux, and on Windows in WSL 2. This is $system."
  # A terminal under Rosetta says x86_64, also on Apple silicon.
  elif [ "$(uname -m)" != arm64 ] &&
    [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" != 1 ]; then
    wrong "AgentOS needs a Mac with Apple silicon (M1 or later). This one has an Intel processor."
  fi
}

is_good_python() {
  if [ "$system" = Linux ]; then
    [ "$(about_python "$1")" = good ]
    return
  fi
  "$1" -I -c '
import platform, sys, venv, ensurepip
raise SystemExit(sys.version_info < (3, 12) or platform.machine() != "arm64")' >/dev/null 2>&1
}

find_python() {
  local name found
  if [ -n "$python" ]; then
    is_good_python "$python" && return
    [ "$system" != Linux ] ||
      wrong "$python is no Python 3.12 or later with venv. Name another one."
    wrong "$python is no Python 3.12 or later for Apple silicon. Name another one."
  fi
  # 3.13 is the version that the tests run on.
  for name in python3.13 python3.12 python3.14 python3; do
    found=$(type -P "$name" || true)
    if [ -n "$found" ] && is_good_python "$found"; then
      python=$found
      return
    fi
  done
  wrong "AgentOS needs Python 3.12 or later, for Apple silicon. Install it with
  brew install python@3.13
or from https://www.python.org/downloads/macos/ and run this again."
}

# Folders on the PATH that you can write to. Those of a Python environment belong to that one.
link_folders() {
  local IFS=: folder
  set -f
  for folder in $PATH; do
    [[ $folder == /* && -d $folder && -w $folder ]] || continue
    [[ -e $folder/activate || -e $folder/conda ]] && continue
    [[ $folder == "$base"/* ]] && continue
    printf '%s\n' "${folder%/}"
  done | awk '!seen[$0]++'
}

choose_link_folder() {
  local found number answer
  if [ -n "$link_folder" ]; then
    [ -d "$link_folder" ] || wrong "There is no folder $link_folder. Create it first."
    [ -w "$link_folder" ] || wrong "You cannot write to $link_folder. Name another folder."
    link_folder=$(cd "$link_folder" && pwd -P)
    return
  fi
  # Where it was before, it stays.
  while IFS= read -r found; do
    if [ -L "$found/agentos" ]; then
      link_folder=$found
      return
    fi
  done < <(link_folders)
  # The usual place on Linux. In WSL the folders of Windows are on the PATH, too: nothing for this.
  if [ "$system" = Linux ]; then
    link_folder="$HOME/.local/bin"
    return
  fi
  found=$(link_folders)
  if [ -z "$found" ]; then
    wrong "No folder on your PATH can be written to. Make one, open a new window, and try again:
  mkdir -p ~/.local/bin
  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc"
  fi
  number=$(printf '%s\n' "$found" | wc -l | tr -d ' ')
  if [ "$number" = 1 ]; then
    link_folder=$found
  elif [ -n "$plan" ]; then
    link_folder="<one of: $(printf '%s' "$found" | tr '\n' ' ')>"
  elif [ ! -t 0 ]; then
    wrong "The command can go into several folders. Choose one with --link-dir:
$found"
  else
    say "Where should the command \"agentos\" be?"
    printf '%s\n' "$found" | awk '{print "  " NR ". " $0}'
    printf 'Number: '
    read -r answer
    [[ $answer =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "$number" ] ||
      wrong "That is not one of the numbers. Nothing was changed."
    link_folder=$(printf '%s\n' "$found" | sed -n "${answer}p")
  fi
}

# The notes are read line by line and never run, whatever stands in them.
noted() { [ ! -f "$state" ] || sed -n "s/^$1=//p" "$state" | head -1; }

write_notes() {
  umask 077
  printf 'program=%s\nprevious=%s\nlink=%s\n' "$1" "$2" "$3" >"$state.new"
  mv -f "$state.new" "$state"
}

put_link() {
  local link=$1 program=$2
  # In one step, so that the command is never missing.
  ln -s "$program" "$link.new.$$"
  if [ "$system" = Linux ]; then
    mv -fT "$link.new.$$" "$link"
  else
    mv -fh "$link.new.$$" "$link"
  fi
}

say_how_to_find_it() {
  local file=.zshrc
  if [ "$system" = Linux ] && [[ ${SHELL:-} != */zsh ]]; then
    file=.bashrc
    # A login on Ubuntu and Debian takes this folder by itself, once it is there.
    if [ "$link_folder" = "$HOME/.local/bin" ] && grep -qs '\.local/bin' "$HOME/.profile" &&
      [ ! -e "$HOME/.bash_profile" ] && [ ! -e "$HOME/.bash_login" ]; then
      say "The command is found from your next login on, in WSL in a new window. In this one, type"
      say "  export PATH=\"$link_folder:\$PATH\""
      return
    fi
  fi
  say "$link_folder is not on your PATH yet. Add it, then open a new window:"
  say "  echo 'export PATH=\"$link_folder:\$PATH\"' >> ~/$file"
}

# Ask the version in $1 about the database. $2 is what to print.
about_database() {
  "$(dirname "$1")/python" - "$2" <<'END'
import sqlite3
import sys

from app.database.schema import SCHEMA_REVISION, current_revision
from app.paths import resolve_app_paths, resolve_database_url


def revision(backup):
    try:
        return current_revision(backup)
    except sqlite3.Error:  # A damaged file. There may be a good one beside it.
        return None


path = resolve_database_url()[1]
if sys.argv[1] == "needs":
    print(SCHEMA_REVISION)
elif sys.argv[1] == "fits":
    # The newest one that this version can read. It was made right before the upgrade.
    made = resolve_app_paths().backups_dir.glob("agentos*.db")
    fitting = [one for one in made if revision(one) == SCHEMA_REVISION]
    print(max(fitting, key=lambda one: one.stat().st_mtime, default=""))
elif path is None or not path.is_file() or path.stat().st_size == 0:
    print("")
elif sys.argv[1] == "has":
    print(current_revision(path) or "")
else:
    from app.database.backup import DatabaseBackupError, DatabaseBackupService

    try:
        print(DatabaseBackupService().backup(path).path)
    except DatabaseBackupError as exc:
        raise SystemExit(f"{exc} ({exc.reason_code})")
END
}

lock_out_others() {
  mkdir -p "$base"
  chmod 700 "$base"
  mkdir "$base/.installing" 2>/dev/null ||
    fail "Another installation is running. If there is none, remove the folder $base/.installing"
  locked=1
}

# The new version did not get through, but may have changed the database. The old one is in use.
put_database_back() {
  local needs has backup
  needs=$(about_database "$in_use" needs) && has=$(about_database "$in_use" has) || return 0
  [ -n "$has" ] && [ "$has" != "$needs" ] || return 0
  backup=$(about_database "$in_use" fits) || backup=""
  if [ -n "$backup" ] && "$in_use" db restore "$backup" --confirm >/dev/null; then
    say "The database is as it was before the upgrade."
  else
    say "The database could not be put back. Close AgentOS and run scripts/install.sh again." >&2
  fi
}

# -- going back ------------------------------------------------------------------------------

go_back() {
  local now before backup="" link needs has answer
  now=$(noted program) before=$(noted previous) link=$(noted link)
  [ -n "$before" ] || fail "There is no version to go back to."
  [ -x "$before" ] || fail "The version before is not there any more: $before"
  [ "$(readlink "$link")" = "$now" ] ||
    fail "$link does not lead to the version that was installed last. Nothing was changed."
  # Only the older version is asked: the newer one may be what does not work.
  needs=$(about_database "$before" needs) || fail "The version before does not start any more."
  has=$(about_database "$before" has) || fail "The database could not be read. Nothing was changed."
  say "Now:    $now"
  say "Before: $before"
  if [ -z "$has" ] || [ "$needs" = "$has" ]; then
    say "Both versions use the same database, so it stays as it is."
  else
    backup=$(about_database "$before" fits) || backup=""
    [ -n "$backup" ] || fail "The older version cannot read today's database, and there is no backup
of an older one. Nothing was changed."
    say "The older version cannot read today's database. It gets the backup from before the upgrade:"
    say "  $backup"
    say "Tasks and changes since then are missing afterwards. Today's database is kept as a backup."
  fi
  [ -z "$plan" ] || return 0
  if [ -n "$backup" ] && [ -z "$yes" ]; then
    [ -t 0 ] || wrong "Nobody can answer here. Add --yes to put the older database back."
    printf 'Put the older database back? Type yes: '
    read -r answer
    [ "$answer" = yes ] || wrong "Nothing was changed."
  fi
  lock_out_others
  [ -z "$backup" ] || "$before" db restore "$backup" --confirm ||
    fail "The database could not be put back, so nothing was changed. Close AgentOS and try again."
  put_link "$link" "$before"
  write_notes "$before" "" "$link"
  finished=1
  say "agentos is the version before again. The newer one stays in $(dirname "$(dirname "$now")")."
}

# -- installing ------------------------------------------------------------------------------

check_computer
if [ -n "$back" ]; then
  go_back
  exit 0
fi

find_python
# The package for testers brings the program ready-made, and no source.
if [ -z "$wheel" ] && [ ! -f "$here/backend/pyproject.toml" ]; then
  for wheel in "$here"/agentos-*.whl; do :; done
  [ -f "$wheel" ] || fail "The program is missing in $here. Unpack the whole file again."
fi
lock="$here/backend/$lock_name"
[ -f "$lock" ] || fail "The list of packages is missing: $lock. Run this from the AgentOS folder."
if [ -n "$wheel" ]; then
  [ -f "$wheel" ] || wrong "There is no file $wheel."
  wheel="$(cd "$(dirname "$wheel")" && pwd -P)/$(basename "$wheel")"
  manifest="$(dirname "$wheel")/release-manifest.json"
  if [ -f "$manifest" ]; then
    "$python" "$here/scripts/release.py" --verify "$manifest" --wheel "$wheel" ||
      fail "This package does not fit its release manifest, so it is not installed."
  fi
  name=$(basename "$wheel")
  [[ $name =~ ^agentos-([0-9][0-9A-Za-z.]*)-py3-none-any\.whl$ ]] ||
    wrong "$name is not an AgentOS package."
  version=${BASH_REMATCH[1]}
else
  version=$(sed -n 's/^version = "\([0-9][0-9A-Za-z.]*\)"$/\1/p' "$here/backend/pyproject.toml" | head -1)
  [ -n "$version" ] || fail "$here/backend/pyproject.toml names no version."
fi
choose_link_folder
link="$link_folder/agentos"
if [ -e "$link" ] && [ ! -L "$link" ]; then
  fail "$link is a program and not a link, so it is left alone. Move it away, or use --link-dir."
fi
old=""
if [ -e "$link" ]; then # A link that leads nowhere is simply made again.
  old=$(readlink "$link")
  [[ $old == /* ]] || old="$link_folder/$old"
  # Every AgentOS begins with this module. Other programs have the same name.
  grep -qs agentos_console "$old" ||
    fail "$link leads to another program, $old. It is left alone. Use --link-dir."
fi
data="$HOME/Library/Application Support/AgentOS"
[ "$system" != Linux ] || data="$HOME/.local/share/AgentOS"
data=${AGENTOS_HOME:-$data}

if [ -n "$plan" ]; then
  say "This would happen. Nothing is changed now."
  say "1. Use $python ($("$python" -V))."
  if [ -n "$wheel" ]; then say "2. Take the package $wheel."; else say "2. Pack AgentOS $version from $here."; fi
  say "3. Make $base/venv-$version, with exactly the packages in $lock (checked by their hashes)."
  say "   If another build of $version is there already, the new one gets a folder beside it."
  say "4. Back up the database in $data, if there is one, and bring it up to date."
  if [ -n "$old" ]; then
    say "5. Change the link $link. It leads to $old now."
    say "   That version stays, so that scripts/install.sh --back can return to it."
  else
    say "5. Make the link $link."
  fi
  say "6. Run agentos setup and agentos doctor."
  exit 0
fi

lock_out_others
mkdir -p "$link_folder" # A new Ubuntu does not have it yet.
work=$(mktemp -d)
if [ -z "$wheel" ]; then
  say "Packing AgentOS $version ..."
  wheel=$("$python" "$here/scripts/release.py" --build-only --out "$work/dist" | tail -1)
fi

# The same package with the same list is there already: nothing to do twice.
mark=$(cat "$wheel" "$lock" | sha256)
folder="$base/venv-$version"
if [ -f "$folder/agentos-installed" ] && [ "$(cat "$folder/agentos-installed")" != "$mark" ]; then
  folder="$folder-${mark:0:8}"
fi
# After an upgrade of Python itself, its old folder can be gone. Then this one is made again.
if [ -f "$folder/agentos-installed" ] && "$folder/bin/python" -c "" 2>/dev/null; then
  say "AgentOS $version is in $folder already."
else
  rm -rf "$folder" # Left over from a run that was stopped, or without its Python.
  target=$folder
  say "Installing into $folder ..."
  "$python" -m venv "$folder"
  # Only ready-made packages: building one would run its code.
  "$folder/bin/python" -m pip install --quiet --only-binary :all: --require-hashes -r "$lock" ||
    fail "The packages could not be installed. Check your internet connection and try again."
  "$folder/bin/python" -m pip install --quiet --no-deps --no-index "$wheel"
  "$folder/bin/python" -m pip check >/dev/null || fail "The installed packages do not fit together."
  said=$("$folder/bin/agentos" --help 2>&1) || fail "The new version does not start. $said"
  printf '%s\n' "$mark" >"$folder/agentos-installed"
fi
program="$folder/bin/agentos"

backup=""
if [ "$old" != "$program" ]; then
  backup=$(about_database "$program" backup) ||
    fail "The database could not be backed up, so nothing was changed. Close AgentOS and try again."
fi
[ -z "$backup" ] || say "Backup of the database: $backup"
[ "$old" = "$program" ] || in_use=$old
# Away from this folder, where a database of an old version may lie.
(cd "$base" && "$program" setup --non-interactive) ||
  fail "The setup did not work, so the command agentos was not changed. The reason stands above."

put_link "$link" "$program"
in_use=""
if [ "$old" != "$program" ]; then
  write_notes "$program" "$old" "$link"
elif [ "$(noted program)" != "$program" ]; then
  write_notes "$program" "" "$link"
fi
finished=1

(cd "$base" && "$program" doctor) || say "The list above says what is still missing."
say ""
say "AgentOS $version is installed. Go to a project folder and type: agentos"
first=$(type -P agentos || true)
if [ -z "$first" ]; then
  say_how_to_find_it
elif [ "$first" != "$link" ]; then
  say "Another agentos comes first on your PATH: $first"
fi
[ -z "$old" ] || [ "$old" = "$program" ] || say "To go back: scripts/install.sh --back"
