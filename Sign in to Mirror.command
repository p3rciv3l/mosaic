#!/bin/zsh
set -eu
cd -- "${0:A:h}/mirror_pipeline"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"
exec uv run --locked python mirror_playwright.py
