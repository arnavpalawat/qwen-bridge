#!/bin/zsh
# Create the qwen-bridge endpoint key as a Modal secret (on the ACTIVE Modal profile)
# and save it to ~/.zshenv, which zsh loads for every shell. The key is never printed.
set -e
cd "$(dirname "$0")/.."
if grep -q "QWEN_BRIDGE_KEY" ~/.zshenv 2>/dev/null; then
  echo "QWEN_BRIDGE_KEY already in ~/.zshenv; not overwriting." >&2
  exit 1
fi
KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
.venv/bin/python -m modal secret create qwen-bridge "QWEN_BRIDGE_KEY=$KEY" >/dev/null
touch ~/.zshenv && chmod 600 ~/.zshenv
echo "export QWEN_BRIDGE_KEY=$KEY" >> ~/.zshenv
echo "done: secret 'qwen-bridge' created on Modal profile $(.venv/bin/python -m modal profile current); key saved to ~/.zshenv"
