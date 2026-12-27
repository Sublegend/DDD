FROM scratch
# "amd64" or "arm64", filled in by BuildKit from --platform
ARG TARGETARCH
# Mozilla's list of certificate authorities, from https://curl.se/docs/caextract.html
COPY ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY bin/${TARGETARCH}/ddd /ddd
LABEL org.opencontainers.image.title="DDD" \
      org.opencontainers.image.description="Backup and disaster recovery for Docker containers and stacks"
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 CMD ["/ddd", "health"]
ENTRYPOINT ["/ddd"]
CMD ["serve"]
