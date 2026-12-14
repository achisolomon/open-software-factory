#!/bin/bash
# Headless Docker for a Mac with no Docker Desktop and no sudo: lima + colima + docker CLI in ~/.local/bin.
set -euo pipefail
BIN="$HOME/.local/bin"; mkdir -p "$BIN" "$HOME/.local/opt"
ARCH="$(uname -m)"   # x86_64 or arm64
latest() { curl -fsSL "https://api.github.com/repos/$1/releases/latest" | sed -n 's/.*"tag_name": *"\(v[^"]*\)".*/\1/p' | head -1; }

if ! command -v limactl >/dev/null; then
  v="$(latest lima-vm/lima)"
  curl -fsSL "https://github.com/lima-vm/lima/releases/download/$v/lima-${v#v}-Darwin-$ARCH.tar.gz" | tar -xz -C "$HOME/.local"
fi
if ! command -v colima >/dev/null; then
  v="$(latest abiosoft/colima)"
  curl -fsSL "https://github.com/abiosoft/colima/releases/download/$v/colima-Darwin-$ARCH" -o "$BIN/colima"
  chmod +x "$BIN/colima"
fi
if ! command -v docker >/dev/null; then
  darch=$([ "$ARCH" = arm64 ] && echo aarch64 || echo x86_64)
  f="$(curl -fsSL "https://download.docker.com/mac/static/stable/$darch/" | grep -o 'docker-[0-9.]*\.tgz' | sort -V | tail -1)"
  curl -fsSL "https://download.docker.com/mac/static/stable/$darch/$f" | tar -xz -C "$HOME/.local/opt"
  ln -sf "$HOME/.local/opt/docker/docker" "$BIN/docker"
fi
export PATH="$BIN:$PATH"
limactl --version; colima version | head -1; docker --version
