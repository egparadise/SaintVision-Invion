# The one product image for ordinary, terminal and savepoint Workspace work.
# Context: this directory plus the compiled inv-supervisor. docs/workload-image.md
#
# The digest is the linux/amd64 manifest of python:3.12-slim-trixie. Nothing is
# downloaded besides this base, so the packages cannot change between builds.
# tools/package_workload_candidate.py accepts only this base and these settings.
FROM python@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd AS runtime
COPY collect_runtime.py /collect_runtime.py
RUN ["/usr/local/bin/python3", "-I", "-B", "/collect_runtime.py", "/runtime"]

FROM scratch
COPY --from=runtime /runtime/ /
COPY --chmod=0755 inv-supervisor /inv-supervisor
ENV PATH=/usr/local/bin:/usr/bin:/bin
LABEL org.opencontainers.image.base.name="docker.io/library/python:3.12-slim-trixie"
LABEL org.opencontainers.image.base.digest="sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd"
LABEL ai.saintvision.supervisor="deadline-v1"
LABEL ai.saintvision.output="bounded-streams-v1"
LABEL ai.saintvision.workspace="snapshot-tmpfs-v1"
LABEL ai.saintvision.checkpoint="workspace-v1"
LABEL ai.saintvision.terminal="pty-v1"
USER 65532:65532
ENTRYPOINT ["/inv-supervisor"]
