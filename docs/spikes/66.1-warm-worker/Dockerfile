# Spike task-66.1: the app image plus a uv-managed CPython 3.14 in the
# sandbox root, and one agent environment for the measurements.
#
# Base: the app image that run.sh builds from scripts/package-app.sh.
ARG APP_IMAGE=local/hagent:spike-66.1
FROM ${APP_IMAGE} AS app

# Layer 1: only CPython 3.14 in the sandbox root (the image size result).
FROM app AS py314
RUN UV_PYTHON_INSTALL_DIR=/opt/sandbox-root/opt/python \
        uv python install 3.14.8 \
    && ln -s /opt/python/cpython-3.14.8-linux-x86_64-gnu/bin/python3.14 \
        /opt/sandbox-root/usr/local/bin/python3.14 \
    # Mount points for the worker binds (design section 9.2). The sandbox
    # root is read-only, so bwrap cannot create them.
    && mkdir -p /opt/sandbox-root/code /opt/sandbox-root/env

# Layer 2: one agent environment with the libraries of the base template
# (design section 8.1). In the design it lives in /data/envs, not in the
# image. The spike puts it in the image only to measure it.
FROM py314 AS env
RUN uv pip install --compile-bytecode \
        --python /opt/sandbox-root/opt/python/cpython-3.14.8-linux-x86_64-gnu/bin/python3.14 \
        --target /opt/spike-env \
        numpy pandas polars pyarrow scipy scikit-learn statsmodels sympy \
        networkx pydantic python-dateutil astral holidays tomlkit pytest \
        hypothesis

FROM env
COPY bench /spike
