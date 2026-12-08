#!/usr/bin/env bash
#SBATCH --job-name=gpu-test
#SBATCH --gres=gpu:1
#SBATCH --time=00:05:00
# usage: sbatch jobs/gpu_test.sbatch [seconds]
source "${GNL_STATE_DIR:?source the lab env.sh first}/env.sh"
"$GNL_PYTHON" "$GNL_REPO/jobs/gpu_work.py" --seconds "${1:-5}"
