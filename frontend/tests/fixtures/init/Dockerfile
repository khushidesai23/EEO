FROM postgres:16.16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93
COPY --chmod=755 initialize.sh /usr/local/bin/initialize
ENTRYPOINT ["/bin/sh", "/usr/local/bin/initialize"]
