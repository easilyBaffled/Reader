#!/bin/bash
set -e

if [ "$(uname)" != "Darwin" ]; then
    echo "set-hostname.sh: macOS only (uses scutil, not available on this platform)." >&2
    exit 1
fi

if [ -z "$1" ]; then
    echo "Usage: $0 <hostname>" >&2
    echo "Example: $0 reader  ->  reachable as reader.local" >&2
    exit 1
fi

current="$(scutil --get LocalHostName 2>/dev/null || echo unknown)"
echo "This will rename this Mac's Bonjour hostname to '$1' (was: $current)."
echo "Requires sudo. Press Ctrl+C to cancel, or Enter to continue..."
read -r

sudo scutil --set LocalHostName "$1"
echo "Done. This machine should now be reachable at http://$1.local"
