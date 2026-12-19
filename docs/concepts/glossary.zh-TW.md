# GH-Self-Runner

GitHub Actions 的 self-hosted runner 共用池：用 Ansible 從 Mac 經 SSH 在一台 Linux 主機上裝好 k3s，把 listener、runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件。

這份是網域詞彙表，只收會被誤用或有歧義的詞。每條是粗體的詞、一段定義、_Avoid_ 列出不要用的說法與原因。

## 用語

**主機**：一台被 Ansible 管的 Linux 機器，在 `inventories/<環境>/hosts.yml` 裡有一筆。環境有 `local`（Mac 上 OrbStack 的 arm64 機器）與之後的新主機。k3s 與共用池都跑在主機上。
_Avoid_：「伺服器」（範圍不清）；「節點」（那是 k3s 的說法，叢集是單節點，講主機就好）

**部署機**：跑 Ansible 的那台，也就是管理者的 Mac。`bundle.yml` 在 Mac 本機跑，`deploy_*.yml` 從 Mac 經 SSH 連到主機跑。主機上不放 repo，也不在主機上跑 Ansible。
_Avoid_：「控制機」「跳板機」（讀者會以為中間還有一台機器）

**叢集**：主機上的單節點 k3s。共用池在 `ci-runners` namespace，觀測元件在自己的 namespace。叢集由這個 repo 安裝，沒有別人先裝。
_Avoid_：「cluster」與「k8s」混著用（中文寫「叢集」，講具體軟體寫 k3s）

**共用池**：`ci-runners` namespace 裡的 listener、runner Pod 與探測，由 `deploy_runner.yml` 部署。所有被服務的 repo 共用同一池名額。只服務 private repo：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼。
_Avoid_：「runner 叢集」「CI 叢集」（共用池只是叢集裡的一個 namespace）

**被服務的 repo**：CI 跑在共用池的 GitHub repo，清單在 `group_vars/all/github_runner.yml` 的 `github_runner_repos`。目前只有 `libterty/floci-bedrock-cli-demo-ci`。workflow 用 repo variable `CI_SELF_HOSTED` 在共用池與 GitHub-hosted 之間切換。
_Avoid_：「使用者 repo」「客戶 repo」（分不清是誰的）

**runner**：GitHub Actions 的 self-hosted runner，在這個 repo 指 `ci-runners` 裡的一個 JIT runner Pod（例如 `floci-bedrock-cli-demo-ci-push-d5703`）：listener 在 GitHub 指派 job 之後建它，只接一個 job，跑完就刪。只跑 CI，不跑部署、不放 secret。
_Avoid_：「CI 機器」「build server」（runner 不是一台主機，是叢集裡的 Pod）；「agent」（GitHub 舊稱，跟 LLM agent 混淆）

**scale set**：GitHub 上 repo 層級的 runner scale set，workflow 的 `runs-on` 寫它的名稱。每個被服務的 repo 有兩個：`<repo>-push`（`push`、`workflow_dispatch`）與 `<repo>-pr`（其他事件）。scale set 由 listener 建立與管理，不裝 ARC。
_Avoid_：「runner group」「label」（`runs-on` 選的是 scale set 的名稱，不是 runner 的 label）

**listener**：`ci-runners` 裡自己寫的 Deployment `ci-listener`，連著每個 repo 的兩個 scale set，決定空出的名額給哪個 scale set，建立與刪除 JIT runner Pod。
_Avoid_：「排程器」單獨使用（容易跟 kube-scheduler 混淆；Pod 放在哪個節點是 kube-scheduler 決定的）

**名額**：共用池裡的一個 runner 位置。整池有硬上限，每個 repo 另有自己的上限，由 listener 計算；數值是設定值，依環境在 inventory 覆寫。
_Avoid_：「runner 數」（容易被讀成某一刻實際存在的 Pod 數）

**節點使用率**：listener 調整名額上限用的訊號：可用記憶體佔節點記憶體容量的比例，與 CPU 用量佔節點 CPU 容量的比例。用量來自 kubelet 的 `/stats/summary`，容量來自 Node 物件的 `status.capacity`。
_Avoid_：「PSI」「主機壓力」指這個訊號（listener 不讀 PSI；使用率看的是用了多少，不是有沒有程式在等資源）

**優先級**：listener 分名額用的兩級：push 優先於 PR。job 屬於哪一級由 workflow 的 `runs-on` 選哪個 scale set 決定；同一個 scale set 裡的先後由 GitHub 決定。
_Avoid_：「PriorityClass」（那是 Kubernetes 決定逐出順序的設定，跟 job 的先後無關）

**探測 job**：CronJob `ci-probe` 每 5 分鐘對每個被服務的 repo 觸發一次的小 workflow，量 runner 能不能接 job，不拿來算排隊時間。真實的 job 在跑時略過，成功的探測 run 跑完就刪掉。
_Avoid_：「health check」（它量的是整條「GitHub 指派 → runner 接 job」的路，不是某個 Pod 活著沒）

**PAT**：GitHub 的 fine-grained personal access token。共用池用兩把：listener 的（Administration 寫入、Actions 讀取）與探測的（Actions 寫入、Metadata 讀取），各自只涵蓋被服務的 repo，在叢集裡各放一個 Secret，只掛給各自的 Pod。
_Avoid_：「token」單獨使用（GitHub 還有 registration token、JIT config，分不清是哪一個）

**PAT 加密檔**：`inventories/<環境>/ci-runner.vault`，兩把 PAT 用 ansible-vault 整檔加密，鍵是 `listener` 與 `probe`。不進版控（`.gitignore` 擋住），只放在管理者的 Mac，要另外備份。部署時 Ansible 在 Mac 上解密，經 SSH 的連線送到主機。
_Avoid_：「token 檔」；「vault」單獨使用（vault 也是密碼的名字）

**vault 密碼**：解開 PAT 加密檔的密碼。只在管理者的 Mac 上、每次執行時從終端機提示輸入；主機、CI、`make check` 都沒有它。換密碼用 `ansible-vault rekey`。
_Avoid_：「vault 密碼檔」當成它的保管方式（它不寫成任何檔案）；「主密碼」「master key」（分不清是哪個系統的）

**打包（bundle）**：在 Mac 上跑 `make deploy-bundle`，把 k3s 的安裝檔、helm、chart、照 digest 存的第三方映像，以及從 `images/` 建的 runner 與工具映像放進 repo 根目錄的 `bundle/`，最後寫 `SHA256SUMS`。之後的 playbook 只讀 `bundle/`，主機不連任何 registry。`bundle/` 不進版控。
_Avoid_：「build」（打包包含下載與建映像兩件事，單講 build 只指建映像）

**匯入**：`airgap_images` 把 bundle 裡的映像 tarball 複製到主機、驗 sha256、`k3s ctr images import`，再核對 digest。Pod 一律 `imagePullPolicy: Never`，只用匯入過的映像。
_Avoid_：「拉映像」「pull」（主機從不連 registry 拉）

**dry-run**：`make deploy-*-check`，也就是 `ansible-playbook --check --diff`。在還沒裝 k3s 的主機上，需要叢集的步驟只印警告並跳過，所以「dry-run 通過」不等於那些步驟驗過了。
_Avoid_：「測試部署」「試跑」（讀者會以為真的裝了東西）

**repo admin**：在 GitHub 上對某個 repo 有 admin 權限的人，能改 repo variable（例如 `CI_SELF_HOSTED`）、管理 repo 的 scale set。任何一位都能透過 PR 讓自己改過的 workflow 在 runner Pod 裡執行。
_Avoid_：「管理者」（那是跑 playbook 的人，兩者不一定是同一個人）；「admin」單獨使用

**管理者**：有 vault 密碼、從 Mac 跑 playbook 的人，在主機上有 sudo。
**root**：Ansible 以 `become` 取得的身分，只用在動主機的步驟（裝 k3s、匯入映像、寫 Secret）。
_Avoid_：「admin」單獨使用（分不清是管理者還是 k8s 的 cluster-admin）
