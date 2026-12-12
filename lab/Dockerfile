# One lab router: FRR for routing, nftables for deny rules, and a netopeer2
# NETCONF server whose confirmed commit provides the revert timer.
#
# Build from the repository root:
#   docker build -t bounded-exposure-lab -f lab/Dockerfile .
FROM debian:bookworm-slim

ARG LIBYANG=f7e0cc1bc99ec9280af1010a94ba8dd8ef448f6d
ARG SYSREPO=fe58e2b46f617bd4e13ce986cd54db6e418f3bcf
ARG LIBNETCONF2=f191449dd20f792479fe95dbc10db41b4845efbf
ARG NETOPEER2=92e18139e996fe9333f441e3521d514b0d5282d9

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates cmake curl frr frr-pythontools iproute2 iputils-ping \
        libpcre2-dev nftables openssl pkg-config procps python3 python3-pip python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    build() { \
        mkdir -p /src/$1 && curl -fsSL https://github.com/$2/archive/$3.tar.gz \
            | tar xz --strip-components=1 -C /src/$1; \
        cmake -S /src/$1 -B /src/$1/build -DCMAKE_BUILD_TYPE=Release -DENABLE_TESTS=OFF $4; \
        cmake --build /src/$1/build -j"$(nproc)"; cmake --install /src/$1/build; ldconfig; \
    }; \
    build libyang CESNET/libyang "$LIBYANG" ""; \
    build sysrepo sysrepo/sysrepo "$SYSREPO" "-DENABLE_EXAMPLES=OFF"; \
    build libnetconf2 CESNET/libnetconf2 "$LIBNETCONF2" "-DENABLE_SSH_TLS=OFF"; \
    build netopeer2 CESNET/netopeer2 "$NETOPEER2" "-DBUILD_CLI=OFF"; \
    rm -rf /src

COPY pyproject.toml README.md LICENSE /opt/bounded-exposure/
COPY src /opt/bounded-exposure/src
COPY lab /opt/bounded-exposure/lab
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir /opt/bounded-exposure \
    && sysrepoctl -i /opt/bounded-exposure/lab/yang/bounded-exposure-lab.yang \
    && sed -i 's/^ospfd=no/ospfd=yes/; s/^bgpd=no/bgpd=yes/' /etc/frr/daemons

ENTRYPOINT ["/bin/sh", "/opt/bounded-exposure/lab/entrypoint.sh"]
