# Image gh-self-runner-tools of the shared pool: the listener and probe from ci-scheduler/ (used by the Deployment and CronJob in roles/github_runner).
# Built and packaged locally by bundle.yml; the host does not pull it from a registry. The build context is ci-scheduler/ (not the repo root).
# Two binaries: /listener and /probe. They run as the non-root numeric uid 65532 (the user of distroless static nonroot).
#
# Both base images are pinned by the digest of the single-platform linux/amd64 manifest (not the multi-platform index).
# How to look it up (2026-12-14, the registry API, anonymously readable, no docker pull needed):
#   golang: first get a token for repository:library/golang:pull from auth.docker.io,
#     GET https://registry-1.docker.io/v2/library/golang/manifests/1.27.5-bookworm (with an OCI index Accept header) returns an index,
#     take the digest of the entry whose platform is linux/amd64, fetch that manifest again, and confirm the sha256 of its content equals it.
#   distroless: GET https://gcr.io/v2/distroless/static-debian12/manifests/nonroot (with an OCI index Accept header),
#     likewise take the linux/amd64 entry and confirm the sha256 of its content.
# golang must be 1.27 or later: actions/scaleset, which the listener uses, needs it. go.mod says go 1.26, and GOTOOLCHAIN=local makes the build use only this image's
# toolchain and not download another version at build time (a local build may not reach the internet).
# To upgrade: change the tag and digest, rerun make deploy-bundle, then deploy.
FROM golang:1.27.5-bookworm@sha256:98a349c745bacbe5a9d82c4bdf1547eae9ce476a7e40a950b9b3fde86dc958f4 AS builder

ENV CGO_ENABLED=0 GOTOOLCHAIN=local
WORKDIR /src

# Copy only go.mod and go.sum first (there is no go.sum while there are no dependencies, hence the wildcard) and fetch dependencies: when the source changes but the dependencies do not, this layer is reused
COPY go.mod go.sum* ./
RUN go mod download

COPY . .
# ./cmd/... builds every main package under cmd/ at once, and the output file name is the directory name (listener, reconcile).
# Adding a cmd needs no change here; if one is missing, the check below fails the build instead of producing an image without the binary
RUN go build -trimpath -ldflags="-s -w" -o /out/ ./cmd/... \
 && test -x /out/listener \
 && test -x /out/reconcile

FROM gcr.io/distroless/static-debian12:nonroot@sha256:52dcfbabb7457ea47c82f6e13af8c8a4a1d9f7b0145142b3ecab20f2b888411d

COPY --from=builder /out/listener /out/reconcile /
USER 65532:65532
