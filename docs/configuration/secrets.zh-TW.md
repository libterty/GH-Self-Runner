[English](./secrets.md) | **繁體中文**

# 機密

部署需要哪些憑證、各放在哪裡，以及哪些東西絕對不能進 repo。部署需要兩把 GitHub PAT，listener 與對帳 job 各一把；Grafana 的管理者密碼在叢集裡產生。PAT 怎麼從 Mac 送進叢集，見[憑證](../spec/ci-runner.zh-TW.md#憑證)；存與換 PAT 的步驟見[共用池維運手冊](../operations/runner-pool.zh-TW.md#把-pat-存進加密檔)。

## 兩把 PAT

兩把都是 fine-grained PAT，在擁有被服務 repo 的帳號底下建，Repository access 只選被服務的 repo（`github_runner_repos` 裡的 repo）：

| PAT | 加密檔裡的鍵 | 環境變數（沒有加密檔時） | 權限 | 放進叢集的 Secret |
|---|---|---|---|---|
| listener | `listener` | `CI_LISTENER_PAT` | Administration：Read and write；Actions：Read-only | `ci-listener-pat` |
| 探測（給對帳用） | `probe` | `CI_PROBE_PAT` | Actions：Read-only；Metadata：Read-only | `ci-reconcile-pat` |

**對帳 job 讀的是存在 `probe` 鍵底下的 PAT**：這個鍵、`CI_PROBE_PAT`、Ansible 變數 `github_runner_probe_pat` 與 `make ci-pat-store FOR=probe` 沿用舊版探測的名字，部署把值複製進 Secret `ci-reconcile-pat`。它的權限是 Actions: Read-only 與 Metadata: Read-only。部署不檢查權限；舊版留下、還有 Actions 寫入的 PAT 照樣能用，所以要照[升級到 v0.4.0](../operations/runner-pool.zh-TW.md#升級到-v040) 縮減。

注意：`actions/scaleset` 接不接受 fine-grained PAT 還沒實測，第一次部署時確認 listener 印出 `reconciled`。

**PAT 不要貼進聊天室、issue、筆記或任何會留存的地方。** listener 的 PAT 可以管理被服務 repo 的 runner；探測的 PAT 可以讀它們的 run 與 job（從沒縮減過的話還能做更多）。

## PAT 放在哪裡

PAT 存在管理者 Mac 上的 `inventories/<環境>/ci-runner.vault`，用 ansible-vault 加密。**加密檔不進 repo，加密了也不進：這個 repo 會公開，公開的加密檔可以被離線暴力破解。** `.gitignore` 排除它；vault 密碼不存在 repo、主機或 CI 的任何地方。

加密檔只在那台 Mac 上，所以要備份到 repo 以外的地方（例如密碼管理工具的附件）。沒有備份時，只能到 GitHub 重建 PAT 再存一次。

存 PAT 時，在 Mac 上 repo 的根目錄執行：

```bash
make ci-pat-store FOR=both
```

`FOR` 選寫哪個鍵：`listener` 或 `probe` 只換那一把，`both` 兩個鍵存同一個值。`ENV` 不給時是 `local`。指令用不回顯的提示問 PAT 與 vault 密碼，不經過參數或環境變數。完整行為見 [PAT 從哪裡來](../spec/ci-runner.zh-TW.md#pat-從哪裡來)。

## 部署時怎麼找 PAT

加密檔存在時，`make deploy-runner` 與 `make deploy-site` 會加 `--ask-vault-pass`。接著 `deploy_runner.yml` 依下面的順序找每一把 PAT：

| 順序 | 來源 | 什麼時候用 |
|---|---|---|
| 1 | 加密檔裡的 `listener` 與 `probe` 鍵 | 加密檔存在、不是 `--check`，而且不是移除 |
| 2 | 環境變數 `CI_LISTENER_PAT` 與 `CI_PROBE_PAT` | 加密檔不存在，或裡面沒有那一把 |
| 3 | 不回顯的提示 | 上面兩個都沒有 |

沒有 listener 的 PAT 就停下，什麼都不改。沒有探測的 PAT 時照常部署 listener，跳過對帳 job。`make remove-runner` 不需要 PAT，也不讀加密檔。

## Grafana 的管理者密碼

`monitoring` 裡沒有 Secret `grafana-admin`（`lgtm_grafana_secret`）時，Ansible 建立它，使用者是 `admin`，密碼是隨機的 32 個英數字元。已經存在就不動，管理者改過的密碼不會被蓋掉。密碼只經 stdin 交給 `kubectl`，不會經過 Mac。細節見 [Grafana 的 admin 密碼](../spec/observability.zh-TW.md#grafana-的-admin-密碼)。

## 不進 repo 的東西

| 路徑 | 是什麼 | 為什麼 |
|---|---|---|
| `inventories/*/ci-runner.vault` | 加密的 PAT | 加密檔公開後可以被暴力破解 |
| `inventories/*/.ci-runner.vault.*` | `make ci-pat-store` 改名前先寫的暫存檔 | 同上 |
| `inventories/*/hosts.yml` | 主機位址與使用者名稱 | 不公開 |
| `inventories/*/host_vars/*.yml`（`*.example.yml` 除外） | 只屬於一台主機的值 | 不公開 |

`make hygiene-check` 擋住 git 追蹤的檔案裡的 GitHub token（classic 與 fine-grained）與 ansible-vault 加密檔，失敗時只列檔名與行號。推上去過的 PAT 一律當作外洩：照[換 PAT](../spec/ci-runner.zh-TW.md#換-pat) 換掉，並撤銷舊的。
