# 共用池的工具映像 gh-self-runner-tools：ci-scheduler/ 的 listener 與探測（roles/github_runner 的 Deployment 與 CronJob 用）。
# 由 bundle.yml 在本機建置並打包，主機不從 registry 拉。建置的 context 是 ci-scheduler/（不是 repo 根目錄）。
# 兩支 binary：/listener、/probe。以非 root 的數字 uid 65532 執行（distroless static nonroot 的使用者）。
#
# 兩個底層映像都依 linux/amd64 單一平台 manifest 的 digest 釘住（不是多平台 index）。
# 查法（2026-12-14，registry API，匿名可讀，不用 docker pull）：
#   golang：先向 auth.docker.io 要 repository:library/golang:pull 的 token，
#     GET https://registry-1.docker.io/v2/library/golang/manifests/1.27.5-bookworm（Accept 帶 OCI index）回 index，
#     取 platform 是 linux/amd64 那筆的 digest，再抓一次那個 manifest、確認內容的 sha256 等於它。
#   distroless：GET https://gcr.io/v2/distroless/static-debian12/manifests/nonroot（Accept 帶 OCI index），
#     同樣取 linux/amd64 那筆並確認內容的 sha256。
# golang 要 1.27 以上：listener 用的 actions/scaleset 需要。go.mod 寫 go 1.26，GOTOOLCHAIN=local 讓建置只用這個映像的
# toolchain，不在建置時下載別的版本（本機建置不一定連得到外網）。
# 升版：換 tag 與 digest，重跑 make deploy-bundle 再部署。
FROM golang:1.27.5-bookworm@sha256:98a349c745bacbe5a9d82c4bdf1547eae9ce476a7e40a950b9b3fde86dc958f4 AS builder

ENV CGO_ENABLED=0 GOTOOLCHAIN=local
WORKDIR /src

# 先只複製 go.mod 與 go.sum（還沒有依賴時沒有 go.sum，所以用萬用字元）抓依賴：原始碼改了、依賴沒變時重用這一層
COPY go.mod go.sum* ./
RUN go mod download

COPY . .
# ./cmd/... 一次建出 cmd/ 底下每個 main package，輸出的檔名就是目錄名（listener、probe）。
# 多一個 cmd 時不用改這裡；少一個時下面的檢查會讓建置失敗，不會建出缺 binary 的映像
RUN go build -trimpath -ldflags="-s -w" -o /out/ ./cmd/... \
 && test -x /out/listener \
 && test -x /out/probe

FROM gcr.io/distroless/static-debian12:nonroot@sha256:52dcfbabb7457ea47c82f6e13af8c8a4a1d9f7b0145142b3ecab20f2b888411d

COPY --from=builder /out/listener /out/probe /
USER 65532:65532
