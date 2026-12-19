# Each login shell gets the variables of /hagent/run/env (design-machine
# section 3.3).
if [ -r /hagent/run/env ]; then
    set -a
    . /hagent/run/env
    set +a
fi
