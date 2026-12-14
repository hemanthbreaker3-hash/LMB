FROM cloudflare/cloudflared:latest AS cf
FROM alpine:latest

RUN apk add --no-cache ca-certificates

COPY --from=cf /usr/local/bin/cloudflared /usr/local/bin/cloudflared
COPY tunnel.sh /script/tunnel.sh
RUN sed -i 's/\r$//' /script/tunnel.sh && chmod +x /script/tunnel.sh

ENTRYPOINT ["/bin/sh", "/script/tunnel.sh"]
