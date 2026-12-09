# Each login shell gets the variables of /opt/hagent/env (design-machine
# section 3.3).
if [ -r /opt/hagent/env ]; then
    set -a
    . /opt/hagent/env
    set +a
fi
