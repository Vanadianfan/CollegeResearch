#!/bin/zsh
set -e

".venv/bin/python" -m rail_data.build.main
echo
".venv/bin/python" -m population_data.build
echo
".venv/bin/python" -m population_data.build_economic
echo
".venv/bin/python" -m population_data.calculate
echo
".venv/bin/python" -m shared.metrics
echo
".venv/bin/python" -m detour.validate
echo
".venv/bin/python" -m visualizers.network_db "rail_network.sqlite" --open
