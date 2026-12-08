# Per-Bot isolated Linux desktop. Use Cua's maintained Ubuntu 24.04 desktop
# image, pinned by multi-architecture digest. The CUA Driver wheel is pinned by
# version and SHA-256 for both supported CPUs.
FROM ghcr.io/trycua/linux:24.04@sha256:a54f40c5d5153d7d93b401081282d0aadc143bfb4352ea4efe65a3b135a0ae01

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/aleggo-cua-driver

RUN set -eux; \
    arch="$(uname -m)"; \
    case "$arch" in \
      x86_64) wheel_url='https://files.pythonhosted.org/packages/2b/b3/c195e9fc8b588a9d04e8c7f51862977ee5856057adbb1db34be1a3d3333b/cua_driver-0.58.1-py3-none-manylinux_2_31_x86_64.whl'; wheel_sha='52c3b28a9cf4dce24dd2a05ccd0d51d950bfb8d76703568a47385827367f40fb' ;; \
      aarch64|arm64) wheel_url='https://files.pythonhosted.org/packages/d3/2d/f679aa5d52855ba13e05ba15796a61ad9244a83bff8823a454444680ee5e/cua_driver-0.58.1-py3-none-manylinux_2_31_aarch64.whl'; wheel_sha='9e12f9b4db102de3f7f0507cf8581b43bd1a5f0e9a26c105906cebf242650c9e' ;; \
      *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    wheel_path="/tmp/cua-driver-0.58.1-${arch}.whl"; \
    curl -fsSL "$wheel_url" -o "$wheel_path"; \
    echo "$wheel_sha  $wheel_path" | sha256sum -c -; \
    /opt/aleggo-cua-driver/bin/python -m pip install --no-cache-dir --force-reinstall --no-deps "$wheel_path"; \
    rm -f "$wheel_path"; \
    driver_bin="$(find /opt/aleggo-cua-driver/lib -path '*/cua_driver/bin/cua-driver' -type f -print -quit)"; \
    test -n "$driver_bin"; \
    install -D -m 0755 "$driver_bin" /usr/local/libexec/aleggo/cua-driver; \
    id cua; \
    install -d -o cua -g cua -m 0700 /home/cua/workspace /run/cua-desktop; \
    rm -rf /workspace; \
    ln -s /home/cua/workspace /workspace

RUN printf '%s\n' \
      '' \
      '[program:aleggo-cua-driver]' \
      'command=/usr/local/bin/aleggo-start-cua-driver' \
      'user=cua' \
      'environment=HOME="/home/cua",USER="cua",DISPLAY=":1",XDG_RUNTIME_DIR="/run/cua-desktop",DBUS_SESSION_BUS_ADDRESS="unix:path=/run/cua-desktop/bus",CUA_DRIVER_BROWSER_NO_SANDBOX="1",CUA_DRIVER_INSTALL_CHANNEL="python_package",CUA_DRIVER_RS_TELEMETRY_ENABLED="false",CUA_DRIVER_RS_UPDATE_CHECK="false",NO_COLOR="1"' \
      'autorestart=true' \
      'startsecs=2' \
      'stdout_logfile=/var/log/supervisor/aleggo-cua-driver.log' \
      'stderr_logfile=/var/log/supervisor/aleggo-cua-driver.error.log' \
      'priority=30' \
      >> /etc/supervisor/supervisord.conf

RUN install -d -m 0755 /usr/local/libexec/aleggo /etc/chromium/policies/managed \
    /etc/opt/chrome/policies/managed /etc/firefox/policies /usr/lib/firefox/distribution

COPY --chmod=0644 egress_proxy.py /usr/local/libexec/aleggo/egress_proxy.py
COPY --chmod=0644 chromium-egress.json /etc/chromium/policies/managed/aleggo-egress.json
COPY --chmod=0644 chromium-egress.json /etc/opt/chrome/policies/managed/aleggo-egress.json
COPY --chmod=0644 firefox-egress.json /etc/firefox/policies/policies.json
COPY --chmod=0644 firefox-egress.json /usr/lib/firefox/distribution/policies.json
COPY entrypoint.sh /usr/local/bin/aleggo-desktop-entrypoint
COPY start-cua-driver.sh /usr/local/bin/aleggo-start-cua-driver
RUN chmod 0755 /usr/local/bin/aleggo-desktop-entrypoint /usr/local/bin/aleggo-start-cua-driver

LABEL com.aleggo.bot-egress="public-only-v1" \
      com.aleggo.bot-desktop="1" \
      com.aleggo.cua-driver="0.58.1" \
      com.aleggo.base-image="sha256:a54f40c5d5153d7d93b401081282d0aadc143bfb4352ea4efe65a3b135a0ae01"

ENTRYPOINT ["/usr/local/bin/aleggo-desktop-entrypoint"]
CMD ["/opt/cua/desktop/entrypoint.sh"]
