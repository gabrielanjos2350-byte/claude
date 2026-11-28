#!/usr/bin/env bash
# Inicia o agente de atendimento (um ciclo a cada 30 minutos). Ctrl+C para parar.
cd "$(dirname "$0")"
[ -f .venv/bin/activate ] && source .venv/bin/activate
exec python -m agente rodar
