FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
RUN apk add --no-cache nginx=1.28.3-r12 iptables=1.8.11-r1 setpriv=2.41.6-r1 \
    && command -v setpriv && command -v iptables
COPY start.sh nginx.conf /opt/
ENTRYPOINT ["/bin/sh", "/opt/start.sh"]