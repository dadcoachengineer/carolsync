FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends icecast2 gettext-base \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /var/log/icecast2 && chown -R icecast2 /var/log/icecast2
COPY icecast.xml.tmpl /etc/icecast2/icecast.xml.tmpl
COPY entrypoint.sh /entrypoint.sh
EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
