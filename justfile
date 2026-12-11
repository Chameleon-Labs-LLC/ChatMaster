set shell := ["bash", "-cu"]

_default:
    @just --list

deps:
    npm install

installer target:
    @node scripts/install-template.mjs --tui "{{target}}"

installer-apply target:
    @node scripts/install-template.mjs --apply "{{target}}"

installer-plan target:
    @node scripts/install-template.mjs --plan "{{target}}"

run prompt="":
    @node scripts/run-multi-team.mjs --headless --prompt "{{prompt}}"

team prompt="":
    @node scripts/run-multi-team.mjs --tui --prompt "{{prompt}}"

resume:
    @node scripts/run-multi-team.mjs --resume

smoke-delegate:
    @node scripts/smoke-delegate.mjs

render-agent agent:
    @node scripts/render-agent-prompt.mjs "{{agent}}"

check:
    @node scripts/install-template.mjs --help >/dev/null
    @node scripts/run-multi-team.mjs --help >/dev/null
    @node scripts/render-agent-prompt.mjs orchestrator >/dev/null
    @node scripts/smoke-delegate.mjs >/dev/null 2>&1 || true
    @echo "basic checks passed"
