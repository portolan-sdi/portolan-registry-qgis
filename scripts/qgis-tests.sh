#!/usr/bin/env bash
# Run tests/in_qgis in the QGIS Docker image that CI uses, with CPU and memory limits.
#
# Usage: scripts/qgis-tests.sh [--qgis 3.34|3.44|4.2] [--cov] [pytest arguments]
#
# The image digest and the test packages come from .github/workflows/qgis.yml.
# QGIS_TEST_CPUS (default 4) and QGIS_TEST_MEMORY (default 8g) set the limits.
# The repository is mounted read-only. pip downloads persist in a Docker volume.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workflow="$root/.github/workflows/qgis.yml"
version="3.44"
pytest_args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --qgis)
      version="$2"
      shift 2
      ;;
    --cov)
      pytest_args+=(--cov=portolan_registry_qgis --cov-config=tests/in_qgis/coverage.ini
        --cov-report=term-missing --cov-fail-under=87)
      shift
      ;;
    -h | --help)
      sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      pytest_args+=("$1")
      shift
      ;;
  esac
done

# The image line follows the name line of the matrix entry for this version.
image="$(awk -v name="name: \"$version " '
  index($0, name) { found = 1 }
  found && $1 == "image:" { print $2; exit }
' "$workflow")"
if [[ -z "$image" ]]; then
  echo "No QGIS $version image in $workflow. Use 3.34, 3.44, or 4.2." >&2
  exit 2
fi
packages="$(sed -n 's/.*\/tmp\/venv\/bin\/pip install \(.*\)$/\1/p' "$workflow" | head -n 1)"
if [[ -z "$packages" ]]; then
  echo "No pip install line in $workflow." >&2
  exit 2
fi

tty=()
[[ -t 1 ]] && tty=(--tty)
echo "QGIS $version: $image" >&2
exec docker run --rm --init "${tty[@]}" \
  --cpus="${QGIS_TEST_CPUS:-4}" --memory="${QGIS_TEST_MEMORY:-8g}" \
  --volume "$root:/src:ro" --volume portolan-qgis-pip:/root/.cache/pip \
  --workdir /src \
  --env QT_QPA_PLATFORM=offscreen --env PYTHONDONTWRITEBYTECODE=1 \
  --env COVERAGE_FILE=/tmp/.coverage --env PACKAGES="$packages" \
  "$image" bash -c '
    set -euo pipefail
    python3 -m venv --system-site-packages /tmp/venv
    # PACKAGES holds several requirement specifiers, so it splits on spaces.
    # shellcheck disable=SC2086
    /tmp/venv/bin/pip install --quiet --disable-pip-version-check $PACKAGES
    exec /tmp/venv/bin/python -m pytest tests/in_qgis -p no:cacheprovider \
      --timeout 120 --timeout-method=thread -o faulthandler_timeout=100 "$@"
  ' bash "${pytest_args[@]}"
