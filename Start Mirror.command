#!/bin/zsh
set -eu
cd -- "${0:A:h}/mirror_pipeline"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"
# Launch once for the participant who agreed to camera capture, PimEyes and public display.
exec uv run --locked python mirror_reveal.py --live --once --desktop --participant-visit --playwright --port 0 --open
