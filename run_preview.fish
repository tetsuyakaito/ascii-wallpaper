#!/usr/bin/env fish
# Compatibility entry point; the Bash wrapper works from any shell.
set -l script_dir (dirname -- (status current-filename))
exec "$script_dir/run_preview.sh" $argv
