#!/bin/sh
# Build the sdist and, from it, the wheel, outside the checkout, and check the wheel: it
# holds exactly the tracked package files and, installed with only the dependencies it
# declares (at their uv.lock versions), imports every module but those that need a soft
# dependency (rest_framework/ and the debug-toolbar middleware).
# Run from the repo root: uv run sh scripts/check_wheel.sh
set -eu
package=django_strawberry_framework
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT

uv build -q -o "$out"
git ls-files "$package" >"$out/tracked"
unzip -Z1 "$out"/*.whl "$package/*" | LC_ALL=C sort | diff "$out/tracked" -

uv export -q -o "$out/lock" --locked --no-dev --no-emit-project --no-hashes
modules=$(sed -nE '/rest_framework|debug_toolbar|__init__/d; s/\.py$//p' "$out/tracked" | tr / .)
# shellcheck disable=SC2086 # one argument per module name
uvx --isolated -c "$out/lock" --with "$out"/*.whl python -I -c '
import importlib, sys, django
from django.conf import settings
apps = ["django.contrib.auth", "django.contrib.contenttypes", "django_strawberry_framework"]
settings.configure(INSTALLED_APPS=apps)
django.setup()
for name in sys.argv[1:]:
    importlib.import_module(name)
' $modules
