#!/bin/bash
# O agendador (cron) chama de hora em hora com --uma-vez-por-dia: o robo so roda
# 1 vez por dia util, na primeira hora em que o Compaq estiver ligado e com internet.
# Para rodar na mao, agora mesmo:  ./rodar.sh
cd "$(dirname "$0")" || exit 1
mkdir -p logs
# flock: se uma execucao anterior ainda estiver rodando, esta nao comeca outra
exec flock -n /tmp/radar-licitacoes.lock \
  python3 buscar_licitacoes.py "$@" >> "logs/radar-$(date +%Y-%m).log" 2>&1
