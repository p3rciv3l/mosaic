#!/bin/zsh
set -eu
cd -- "${0:A:h}/mirror_pipeline"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"
# Only for a staffed session with verbal consent from every participant before entry.
exec uv run --locked python -u mirror_ipad.py --live-visits --open
