#!/bin/zsh
set -eu
cd -- "${0:A:h}/mirror_pipeline"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"
# Starting this private self-test authorizes Chrome for one search of my own photo.
exec uv run --locked python mirror_reveal.py --live --once --desktop --authorize-chrome-self-test --playwright --port 0 --open
