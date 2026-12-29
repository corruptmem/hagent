# Each login shell gets the variables of hagent.
if [ -r /hagent/run/env ]; then
    set -a
    . /hagent/run/env
    set +a
fi
